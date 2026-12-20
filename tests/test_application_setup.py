import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/setup-application.sh"
ORIGIN = "https://portal.sample.ts.net"
CHART = "oci://ghcr.io/hehmde-lab/home-platform/charts/application"
ICON = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="


class ApplicationSetupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        registry = tempfile.TemporaryDirectory()
        cls.addClassCleanup(registry.cleanup)
        cls.registry = registry.name
        chart = SCRIPT.parents[1] / "helm/application"
        legacy = Path(cls.registry) / "application"
        legacy.mkdir()
        (legacy / "Chart.yaml").write_text(
            (chart / "Chart.yaml").read_text().split("annotations:")[0]
        )
        (legacy / "values.yaml").write_text(
            "components: {}\nregistryPullSecret: {enabled: false, name: ghcr-pull}\n"
        )
        for path, version, source in (
            (legacy, "0.16.1", "c" * 40),
            (chart, "0.17.2", "b" * 40),
            (chart, "0.18.1", "a" * 40),
            (chart, "0.19.1", "main"),
        ):
            subprocess.run(
                [
                    "helm",
                    "package",
                    path,
                    "--destination",
                    cls.registry,
                    "--version",
                    version,
                    "--app-version",
                    source,
                ],
                check=True,
                capture_output=True,
            )

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.script = root / "platform/scripts/setup-application.sh"
        for name in (
            "setup-application.sh",
            "release/application-release.py",
            "lib/platform-credentials.sh",
            "lib/release-token.py",
        ):
            target = self.script.parent / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(SCRIPT.parent / name, target)
        self.values = root / "sample/platform-values.yaml"
        self.values.parent.mkdir()
        self.values.write_text("{}")
        self.log = root / "upgrades"
        self.resolutions = root / "resolutions"
        (self.script.parent / "release/platform_image.py").write_text("""
import os
def latest_digest(name):
    assert os.environ["HELM_REGISTRY_CONFIG"]
    with open(os.environ["RESOLUTIONS"], "a") as trace:
        print(name, file=trace)
    if os.getenv("FAIL_RESOLVE") == name:
        raise SystemExit("Cannot resolve provisioning image")
    return "sha256:" + {"kubectl": "a", "mc": "b"}[name] * 64
""")
        kubectl = root / "kubectl"
        kubectl.write_text("""#!/usr/bin/env python3
import os, sys
assert "fixture-release-token" not in os.environ.values()
args = sys.argv[1:]
if args == ["-n", "platform", "get", "ingress", "platform-authentik-portal", "-o", "json"]:
    print(os.environ["PORTAL"])
    sys.exit(int(os.getenv("FAIL_PORTAL", "0")))
if args[:2] == ["create", "namespace"]:
    print("kind: Namespace")
elif args[:2] == ["apply", "-f"]:
    sys.stdin.read()
    with open(os.environ["LOG"] + ".applied", "w") as log:
        log.write("applied")
elif len(args) > 4 and args[2:4] == ["get", "secret"]:
    print(os.getenv("REGISTRY_STATE", ""), end="")
elif args[:2] == ["create", "-f"]:
    if "registry_token" in os.environ:
        sys.exit(3)
    payload = sys.stdin.read()
    if os.getenv("SECRET_CREATE_FAIL"):
        print(payload, file=sys.stderr)
        sys.exit(1)
    with open(os.environ["SECRET_LOG"], "w") as log:
        log.write(payload)
else:
    sys.exit(2)
""")
        kubectl.chmod(0o755)
        helm = root / "helm"
        self.trace = root / "helm-trace"
        helm.write_text("""#!/usr/bin/env python3
import json, os, shutil, sys
from pathlib import Path
assert "fixture-release-token" not in os.environ.values()
args = sys.argv[1:]
with open(os.environ["TRACE"], "a") as trace:
    print(json.dumps(args), file=trace)
auth = Path(os.environ["HELM_REGISTRY_CONFIG"])
if args[0] == "pull":
    assert args[1] == os.environ["EXPECTED_CHART"]
    if os.getenv("DENY_PULL") or (os.getenv("NEEDS_LOGIN") and not auth.exists()):
        sys.exit(1)
    version = args[args.index("--version")+1] if "--version" in args else "0.18.1"
    name = "application-" + version + ".tgz"
    package = Path(os.environ["PACKAGES"]) / os.getenv("SUBSTITUTE_PACKAGE", name)
    shutil.copy(package, Path(args[args.index("--destination") + 1]) / name)
    if os.getenv("CHANGE_DURING_PULL"):
        Path(os.environ["LOG"] + ".changed").write_text(os.environ["CHANGE_DURING_PULL"])
elif args[:3] == ["registry", "login", "ghcr.io"]:
    token = sys.stdin.read().strip()
    assert "--password-stdin" in args and token == "fixture-chart-token"
    assert token not in os.environ.values() and token not in args
    if os.getenv("LOGIN_FAIL"):
        print(token, file=sys.stderr)
        sys.exit(1)
    auth.write_text("{}")
elif args[0] in ("show", "template"):
    os.execv(os.environ["HELM"], ["helm", *args])
elif args[0] == "list":
    status = os.getenv("STATUS")
    chart = os.getenv("INSTALLED_CHART", "application-0.17.2")
    source = os.getenv("INSTALLED_SOURCE", "b" * 40)
    change = Path(os.environ["LOG"] + ".changed")
    if change.exists() and change.read_text() == "chart":
        chart, source = "application-0.18.1", "a" * 40
    release = {"name":"sample", "status":status, "chart":chart, "app_version":source,
               "revision":"3" if change.exists() else "2"}
    print(json.dumps([release] if status else []))
elif args[0] == "get":
    active = os.getenv("ACTIVE") == "true" or os.path.exists(os.environ["LOG"] + ".active")
    routes = {"routes":{"enabled":active}} if os.getenv("OLD_ROUTES") else {"routesEnabled":active,"routes":[]}
    print(json.dumps({"gateway":{"origin":os.environ["OLD_ORIGIN"], **routes}}))
elif args[0] == "upgrade":
    files = [Path(args[i + 1]) for i, arg in enumerate(args) if arg == "-f"]
    for path in files:
        if path.name == "provision-images.json":
            assert "--install" in args
            assert json.loads(path.read_text()) == json.loads(os.environ["EXPECTED_TOOLS"])
    icons = [f for f in files if f.name == "icon.json"]
    if "CHECK_ICON" in os.environ and "--install" in args:
        assert len(icons) == 1
        assert json.loads(icons[0].read_text()) == {
            "gateway": {"icon": None, "iconPng": os.environ["CHECK_ICON"]}
        }
    else:
        assert not icons
    if os.getenv("CHECK_DIGEST") and "--install" in args:
        values, overrides = files[0], files[-1]
        assert Path(values).read_text().strip() == os.environ["DECLARATION"]
        with open(overrides) as source:
            image = json.load(source)["components"]["web"]["image"]
        assert image == {"digest": os.environ["CHECK_DIGEST"], "repository": "ghcr.io/lab/app/web"}
    with open(os.environ["LOG"], "a") as log:
        print(json.dumps(args), file=log)
    sys.exit(int(os.getenv("FAIL_UPGRADE", "0")))
else:
    sys.exit(2)
""")
        helm.chmod(0o755)
        self.env = {
            "HOME": str(root),
            "HELM_REGISTRY_CONFIG": str(root / "config.json"),
            "TRACE": str(self.trace),
            "EXPECTED_CHART": CHART,
            "PACKAGES": self.registry,
            "APP_NAME": "sample",
            "PORTAL": self.portal("portal.sample.ts.net"),
            "OLD_ORIGIN": ORIGIN,
            "LOG": str(self.log),
            "RESOLUTIONS": str(self.resolutions),
            "HELM": shutil.which("helm"),
            "SECRET_LOG": str(root / "secret-log"),
            "PATH": f"{root}:{os.environ['PATH']}",
        }

    @staticmethod
    def portal(*hosts, controller="traefik"):
        rules = [{"host": host} for host in hosts]
        return json.dumps({"spec": {"ingressClassName": controller, "rules": rules}})

    def invoke(self, *args, success=True, **env):
        self.trace.unlink(missing_ok=True)
        self.log.with_suffix(".changed").unlink(missing_ok=True)
        result = subprocess.run(
            [self.script, *args],
            env=self.env | env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.output = result.stdout
        self.error = result.stderr
        self.assertEqual(result.returncode == 0, success, result.stderr)
        if not self.log.exists():
            return []
        upgrades = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.log.unlink()
        return upgrades

    def helm_calls(self, command):
        calls = [json.loads(line) for line in self.trace.read_text().splitlines()]
        return [args for args in calls if args[0] == command]

    def test_deploy_waits_for_closed_registration_then_reuses_release(self):
        overrides = self.values.parent / "release inputs.yaml"
        overrides.write_text("gateway: {mobile: {enabled: true}}")
        closed, opened = self.invoke(APP_OVERRIDES_FILE=str(overrides))
        (pull,) = self.helm_calls("pull")
        self.assertEqual(pull[1], CHART)
        self.assertNotIn("--version", pull)
        package = Path(closed[2])
        self.assertEqual(package.name, "application-0.18.1.tgz")
        self.assertEqual(closed[2], opened[2])
        self.assertIn(["show", "values", str(package)], self.helm_calls("show"))
        self.assertFalse(package.exists())
        self.assertFalse(self.helm_calls("registry"))
        for args in (closed, opened):
            self.assertEqual(args[args.index("--namespace") + 1], "sample")
            self.assertIn("--wait-for-jobs", args)
            self.assertIn("gateway.automaticReconciliation=true", args)
            self.assertIn("gateway.registration.enabled=true", args)
            self.assertEqual(
                args[args.index("--set-string") + 1], f"gateway.origin={ORIGIN}"
            )
        self.assertEqual(Path(closed[closed.index("-f") + 1]).resolve(), self.values)
        self.assertIn(str(overrides), closed)
        self.assertIn("gateway.routesEnabled=false", closed)
        self.assertIn("gateway.policyConfigured=false", closed)
        self.assertIn("--reset-then-reuse-values", opened)
        self.assertNotIn("-f", opened)
        self.assertIn("gateway.routesEnabled=true", opened)
        self.assertIn("gateway.policyConfigured=true", opened)

    def test_provision_images_follow_merged_values_once_per_deploy(self):
        kubectl = {"tooling": {"kubectlImage": {"tag": "sha256:" + "a" * 64}}}
        mc = {"silo": {"clientImage": {"tag": "sha256:" + "b" * 64}}}
        override = self.log.parent / "tools.yaml"
        self.values.write_text(
            "infrastructure: {database: {enabled: true}, media: {enabled: true}}"
        )
        for settings, images, expected in (
            ({}, ["kubectl", "mc"], kubectl | mc),
            ({"infrastructure": {"media": {"enabled": False}}}, ["kubectl"], kubectl),
            (
                {"infrastructure": {"database": {"enabled": False}}},
                ["kubectl", "mc"],
                kubectl | mc,
            ),
            ({"tooling": {"kubectlImage": {"tag": "sha256:" + "d" * 64}}}, ["mc"], mc),
            (
                {"silo": {"clientImage": {"repository": "example.org/mc"}}},
                ["kubectl"],
                kubectl,
            ),
            ({"infrastructure": {"runProvisionJobs": False}}, [], {}),
        ):
            with self.subTest(settings=settings):
                self.resolutions.unlink(missing_ok=True)
                override.write_text(json.dumps(settings))
                closed, opened = self.invoke(
                    "--overrides", str(override), EXPECTED_TOOLS=json.dumps(expected)
                )
                resolved = (
                    self.resolutions.read_text().splitlines()
                    if self.resolutions.exists()
                    else []
                )
                self.assertEqual(resolved, images)
                self.assertEqual(
                    any(arg.endswith("provision-images.json") for arg in closed),
                    bool(images),
                )
                self.assertIn("--reset-then-reuse-values", opened)
                self.assertNotIn("-f", opened)

    def test_provision_lookup_failure_precedes_cluster_writes(self):
        self.values.write_text(
            "registryPullSecret: {enabled: true}\ninfrastructure: {media: {enabled: true}}"
        )
        self.assertFalse(self.invoke("register", FAIL_RESOLVE="mc", success=False))
        self.assertIn("Cannot resolve provisioning image", self.error)
        self.assertFalse(self.log.with_suffix(".applied").exists())
        self.assertFalse(self.helm_calls("upgrade"))

    def test_optional_icon_resolves_next_to_values_and_only_on_registration(self):
        icon = self.values.with_name("platform-icon.png")
        icon.write_bytes(base64.b64decode(ICON))
        closed, opened = self.invoke(CHECK_ICON=ICON)
        self.assertNotIn(ICON, self.trace.read_text() + self.output + self.error)
        self.assertNotIn("-f", opened)
        self.assertFalse(
            Path(next(v for v in closed if v.endswith("icon.json"))).exists()
        )
        self.values.write_text("gateway: {icon: null}")
        self.invoke("register", CHECK_ICON=ICON)
        self.values.write_text('gateway: {icon: ""}')
        self.invoke("register", CHECK_ICON="")
        self.values.write_text(f"gateway: {{iconPng: {ICON}}}")
        self.invoke("register")
        self.values.write_text('gateway: {iconPng: ""}')
        self.invoke("register")

    def test_icon_override_relative_to_values_and_unsafe_files_fail_closed(self):
        override = self.log.parent / "override.yaml"
        override.write_text("gateway: {icon: ./assets/logo.2.png}")
        args = ("register", "--overrides", str(override))
        self.assertFalse(self.invoke(*args, success=False))
        folder = self.values.parent / "assets"
        folder.mkdir()
        path = folder / "logo.2.png"
        path.write_bytes(base64.b64decode(ICON))
        self.invoke(*args, CHECK_ICON=ICON)
        for content in (b"", b"<svg/>", b"x" * 32769):
            path.write_bytes(content)
            self.assertFalse(self.invoke(*args, success=False))
            self.assertFalse(self.helm_calls("list"))
        path.unlink()
        outside = self.log.parent / "logo.2.png"
        outside.write_bytes(base64.b64decode(ICON))
        path.symlink_to(outside)
        self.assertFalse(self.invoke(*args, success=False))
        path.unlink()
        folder.rmdir()
        folder.symlink_to(self.log.parent, target_is_directory=True)
        self.assertFalse(self.invoke(*args, success=False))

    def test_explicit_icon_is_required_and_excludes_legacy_input(self):
        for fields in (
            {"icon": "./platform-icon.png"},
            {"icon": "./platform-icon.png", "iconPng": ICON},
            {"icon": "", "iconPng": ""},
            {"icon": True},
            {"icon": "https://example.org/logo.png"},
            {"icon": "/logo.png"},
            {"icon": "./../logo.png"},
            {"icon": "logo.png?ref=main"},
            {"icon": "x" * 252 + ".png"},
        ):
            with self.subTest(fields=fields):
                self.values.write_text(json.dumps({"gateway": fields}))
                self.assertFalse(self.invoke("register", success=False))
                self.assertIn("gateway.icon", self.error)
                self.assertFalse(self.helm_calls("list"))

    def test_arguments_select_application_values_overrides_and_mode(self):
        alternate = self.values.parent / "alternate.yaml"
        alternate.write_text("{}")
        overrides = self.values.parent / "overrides.yaml"
        overrides.write_text("{}")
        (closed,) = self.invoke(
            "--app",
            "sample",
            "--values",
            str(alternate),
            "--overrides",
            str(overrides),
            "register",
            APP_NAME="wrong",
            APP_VALUES_FILE="/missing",
        )
        self.assertIn(str(alternate), closed)
        self.assertIn(str(overrides), closed)
        self.assertIn("gateway.routesEnabled=false", closed)
        self.invoke("--app", success=False, APP_NAME="")
        self.invoke(success=False, APP_NAME="")

    @unittest.skipIf(os.name == "nt", "requires a Unix pseudo-terminal")
    def test_application_name_and_missing_values_are_prompted(self):
        import pty

        master, slave = pty.openpty()
        try:
            process = subprocess.Popen(
                [self.script, "register"],
                env=self.env | {"APP_NAME": ""},
                stdin=slave,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            os.close(slave)
            os.write(master, b"sample\n")
            _, error = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0, error)
        finally:
            os.close(master)
        self.log.unlink()
        missing = self.values.parent / "missing.yaml"
        master, slave = pty.openpty()
        try:
            process = subprocess.Popen(
                [self.script, "register", "--values", str(missing)],
                env=self.env,
                stdin=slave,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            os.close(slave)
            os.write(master, (str(self.values) + "\n").encode())
            _, error = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0, error)
        finally:
            os.close(master)

    def test_rejected_restage_does_not_prepare_registry(self):
        self.values.write_text("registryPullSecret: {enabled: true}")
        upgrades = self.invoke(
            "register",
            success=False,
            STATUS="deployed",
            ACTIVE="true",
        )
        self.assertFalse(upgrades)
        self.assertFalse(self.log.with_suffix(".applied").exists())
        self.assertFalse(Path(self.env["SECRET_LOG"]).exists())

    def test_registry_secret_preflight_fails_closed_and_reuses_valid_secret(self):
        self.values.write_text("registryPullSecret: {enabled: true}")
        self.assertFalse(self.invoke(success=False))
        self.assertFalse(self.invoke(success=False, REGISTRY_STATE="Opaque present"))
        overrides = self.values.with_name("registry.yaml")
        overrides.write_text("registryPullSecret: {name: custom-pull}")
        (closed,) = self.invoke(
            "register",
            "--overrides",
            str(overrides),
            REGISTRY_STATE="kubernetes.io/dockerconfigjson present",
        )
        self.assertIn("gateway.routesEnabled=false", closed)

    def test_invalid_merged_registry_settings_cannot_mutate(self):
        self.values.write_text("registryPullSecret: {enabled: true}")
        overrides = self.values.with_name("registry.yaml")
        for setting in ("name: ../invalid", 'enabled: "true"', "name: null"):
            overrides.write_text("registryPullSecret: {" + setting + "}")
            self.assertFalse(self.invoke("--overrides", str(overrides), success=False))
            self.assertFalse(self.log.with_suffix(".applied").exists())

    @unittest.skipIf(os.name == "nt", "requires a Unix pseudo-terminal")
    def test_missing_registry_secret_is_created_from_hidden_input(self):
        import base64
        import pty

        self.values.write_text("registryPullSecret: {enabled: true, name: custom-pull}")
        master, slave = pty.openpty()
        try:
            process = subprocess.Popen(
                [self.script, "register"],
                env=self.env | {"registry_token": "inherited"},
                stdin=slave,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            os.close(slave)
            os.write(master, b"test-user\ntest-token\n")
            output, error = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0, error)
            self.assertNotIn("test-token", output + error)
            secret = json.loads(Path(self.env["SECRET_LOG"]).read_text())
            self.assertEqual(secret["metadata"]["name"], "custom-pull")
            config = json.loads(secret["stringData"][".dockerconfigjson"])
            self.assertEqual(
                base64.b64decode(config["auths"]["ghcr.io"]["auth"]),
                b"test-user:test-token",
            )
        finally:
            os.close(master)

    @unittest.skipIf(os.name == "nt", "requires a Unix pseudo-terminal")
    def test_registry_creation_failure_does_not_expose_credentials(self):
        import pty

        self.values.write_text("registryPullSecret: {enabled: true}")
        master, slave = pty.openpty()
        try:
            process = subprocess.Popen(
                [self.script, "register"],
                env=self.env | {"SECRET_CREATE_FAIL": "true"},
                stdin=slave,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            os.close(slave)
            os.write(master, b"test-user\ntest-token\n")
            output, error = process.communicate(timeout=30)
            self.assertNotEqual(process.returncode, 0)
            self.assertNotIn("test-token", output + error)
            self.assertNotIn("dGVzdC11c2VyOnRlc3QtdG9rZW4=", output + error)
            self.assertFalse(self.log.exists())
        finally:
            os.close(master)

    def test_activation_requires_successful_registration(self):
        self.assertFalse(self.invoke("activate", success=False))
        self.assertFalse(self.invoke("activate", success=False, STATUS="failed"))
        self.values.unlink()
        (opened,) = self.invoke("activate", STATUS="deployed")
        (pull,) = self.helm_calls("pull")
        self.assertEqual(pull[pull.index("--version") + 1], "0.17.2")
        self.assertEqual(Path(opened[2]).name, "application-0.17.2.tgz")
        self.assertFalse(Path(opened[2]).exists())
        self.assertIn("--reset-then-reuse-values", opened)
        self.assertIn("gateway.automaticReconciliation=true", opened)
        self.assertIn("gateway.routesEnabled=true", opened)

    def test_reviewed_chart_version_pins_both_upgrades(self):
        closed, opened = self.invoke("--chart-version", "0.17.2")
        (pull,) = self.helm_calls("pull")
        self.assertEqual(pull[pull.index("--version") + 1], "0.17.2")
        self.assertEqual(Path(closed[2]).name, "application-0.17.2.tgz")
        self.assertEqual(closed[2], opened[2])

    @unittest.skipIf(os.name == "nt", "requires a Unix pseudo-terminal")
    def test_chart_login_is_private_and_reused_without_creating_image_secret(self):
        import pty

        for fail in (True, False):
            with self.subTest(fail=fail):
                master, slave = pty.openpty()
                try:
                    process = subprocess.Popen(
                        [self.script, "register"],
                        env=self.env
                        | {
                            "NEEDS_LOGIN": "1",
                            "LOGIN_FAIL": "1" if fail else "",
                            "token": "inherited",
                        },
                        stdin=slave,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    os.close(slave)
                    os.write(master, b"chart-user\nfixture-chart-token\n")
                    output, error = process.communicate(timeout=30)
                finally:
                    os.close(master)
                self.assertNotIn(
                    "fixture-chart-token", output + error + self.trace.read_text()
                )
                self.assertEqual(process.returncode == 0, not fail, error)
                self.assertEqual(self.log.exists(), not fail)
                self.assertFalse(Path(self.env["SECRET_LOG"]).exists())
        self.log.unlink()
        self.assertEqual(
            Path(self.env["HELM_REGISTRY_CONFIG"]).stat().st_mode & 0o777, 0o600
        )
        self.invoke("register", NEEDS_LOGIN="1")
        self.assertFalse(self.helm_calls("registry"))

    def test_unavailable_invalid_or_mismatched_chart_cannot_mutate(self):
        self.values.write_text("registryPullSecret: {enabled: true}")
        for args, env in (
            ([], {"DENY_PULL": "1"}),
            (["--chart-version", "0.19.1"], {}),
            (
                ["--chart-version", "0.17.2"],
                {"SUBSTITUTE_PACKAGE": "application-0.18.1.tgz"},
            ),
            (
                ["--chart-version", "0.17.2"],
                {
                    "STATUS": "deployed",
                    "INSTALLED_CHART": "application-0.18.1",
                    "INSTALLED_SOURCE": "a" * 40,
                },
            ),
            (["--chart-version", ""], {}),
            (["--chart-version", "latest"], {}),
        ):
            with self.subTest(args=args, env=env):
                self.assertFalse(
                    self.invoke(
                        *args,
                        success=False,
                        REGISTRY_STATE="kubernetes.io/dockerconfigjson present",
                        **env,
                    )
                )
                self.assertFalse(self.log.with_suffix(".applied").exists())

    def test_activation_requires_matching_published_registration(self):
        self.assertFalse(
            self.invoke(
                "activate",
                "--chart-version",
                "0.18.1",
                success=False,
                STATUS="deployed",
            )
        )
        for env in (
            {"INSTALLED_CHART": "application-0.1.0", "INSTALLED_SOURCE": ""},
            {"INSTALLED_SOURCE": "c" * 40},
            {"CHANGE_DURING_PULL": "chart"},
            {"CHANGE_DURING_PULL": "revision"},
        ):
            with self.subTest(env=env):
                self.assertFalse(
                    self.invoke("activate", success=False, STATUS="deployed", **env)
                )

    def test_legacy_local_chart_can_register_with_published_chart(self):
        (closed,) = self.invoke(
            "register",
            STATUS="deployed",
            INSTALLED_CHART="application-0.1.0",
            INSTALLED_SOURCE="",
        )
        self.assertEqual(Path(closed[2]).name, "application-0.18.1.tgz")
        self.assertIn("gateway.routesEnabled=false", closed)

    def test_app_inputs_cannot_add_gateway_support_to_an_old_chart(self):
        self.values.write_text(
            "registryPullSecret: {enabled: true}\n"
            "gateway: {registration: {enabled: true}, automaticReconciliation: true}\n"
        )
        self.assertFalse(
            self.invoke(
                "register",
                "--chart-version",
                "0.16.1",
                success=False,
                REGISTRY_STATE="kubernetes.io/dockerconfigjson present",
            )
        )
        self.assertFalse(self.log.with_suffix(".applied").exists())
        self.assertFalse(
            self.invoke(
                "activate",
                success=False,
                STATUS="deployed",
                INSTALLED_CHART="application-0.16.1",
                INSTALLED_SOURCE="c" * 40,
            )
        )

    def isolate_release_tools(self):
        # Never invoke a developer's real GitHub CLI or system package manager.
        root = self.log.parent
        self.env["PATH"] = str(root)
        for command in ("bash", "dirname", "mktemp", "rm", "python3", "mkdir", "cat"):
            (root / command).symlink_to(shutil.which(command))

    def test_missing_gh_stops_before_pulling_and_local_inputs_still_work(self):
        self.isolate_release_tools()
        self.assertFalse(self.invoke("--latest-release", "lab/app", success=False))
        self.assertNotIn("Malformed application release data", self.error)
        self.assertIn("init-server.sh", self.error)
        self.assertNotIn("apt-get", self.error)
        self.assertFalse(self.trace.exists())
        self.invoke("register")
        self.invoke("activate", STATUS="deployed")

    @unittest.skipIf(os.name == "nt", "requires a Unix pseudo-terminal")
    def test_github_token_prompt_and_opt_in_reuse(self):
        import pty
        import termios
        import time

        self.isolate_release_tools()
        apt = self.log.with_name("apt-get")
        apt.write_text('#!/usr/bin/env bash\necho apt-get >> "$HOME/actions"\nexit 1\n')
        apt.chmod(0o755)

        def respond(answer, success=False, **env):
            master, slave = pty.openpty()
            try:
                process = subprocess.Popen(
                    [self.script, "--latest-release", "lab/app"],
                    env=self.env | {"release_token": "inherited"} | env,
                    stdin=slave,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                os.close(slave)
                if success:
                    # Wait for the hidden read before sending the token over the PTY.
                    deadline = time.monotonic() + 10
                    while termios.tcgetattr(master)[3] & termios.ECHO:
                        if process.poll() is not None or time.monotonic() > deadline:
                            process.kill()
                            process.communicate()
                            self.fail("GitHub token prompt did not disable echo")
                        time.sleep(0.01)
                os.write(master, (answer + "\n").encode())
                output, error = process.communicate(timeout=30)
            finally:
                os.close(master)
            self.assertEqual(process.returncode == 0, success, error)
            self.assertEqual(self.log.exists(), success)
            self.assertNotIn("fixture-release-token", output + error)
            self.assertFalse(actions.exists())
            return output + error

        actions = self.log.with_name("actions")
        saved = self.log.parent / ".home-platform/github/lab+app.token"
        self.assertIn("init-server.sh", respond(""))
        self.mock_release()
        self.env["REQUIRE_TOKEN"] = "1"
        self.assertIn("cancelled", respond(""))
        self.assertEqual(respond("invalid").count("input hidden"), 1)
        for key in ("GH_TOKEN", "GITHUB_TOKEN"):
            message = respond("fixture-release-token", **{key: "fixture-only-token"})
            self.assertIn("Bad credentials", message)
            self.assertNotIn("fixture-only-token", message)
            self.assertNotIn("input hidden", message)
        self.assertFalse(self.trace.exists())
        message = respond("fixture-release-token\n", success=True)
        self.assertIn("input hidden", message)
        self.assertNotIn("fixture-release-token", self.trace.read_text())
        self.assertFalse(saved.exists())
        self.log.unlink()

        message = respond("fixture-release-token\ny", success=True)
        self.assertIn("Save this token", message)
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.assertEqual(saved.parent.stat().st_mode & 0o777, 0o700)
        self.log.unlink()
        self.invoke("--latest-release", "lab/app")
        self.assertNotIn("Bad credentials", self.error)
        self.assertNotIn("fixture-release-token", self.output + self.error)
        self.invoke("--latest-release", "other/app", success=False)
        self.assertIn("Bad credentials", self.error)
        self.assertNotIn("Saved token failed", self.error)

        saved.write_text("expired")
        self.invoke("--latest-release", "lab/app", success=False)
        self.assertIn("Bad credentials", self.error)
        self.assertNotIn("Save this token", respond("invalid"))
        self.assertEqual(saved.read_text(), "expired")
        respond("fixture-release-token\nyes", success=True)
        self.log.unlink()
        self.invoke("--latest-release", "lab/app")
        self.invoke("--latest-release", "lab/app", GH_TOKEN="invalid", success=False)

    def test_github_token_storage_refuses_unsafe_paths(self):
        self.mock_release()
        saved = self.log.parent / ".home-platform/github/lab+app.token"
        self.log.parent.chmod(0o775)
        self.invoke("--latest-release", "lab/app")
        self.assertFalse(saved.parent.exists())
        self.log.parent.chmod(0o700)
        saved.parent.mkdir(parents=True)
        saved.parent.parent.chmod(0o700)
        saved.parent.chmod(0o700)
        saved.write_text("fixture-release-token")
        saved.chmod(0o644)

        def denied():
            self.invoke("--latest-release", "lab/app", success=False, REQUIRE_TOKEN="1")
            self.assertNotIn("fixture-release-token", self.output + self.error)
            self.assertFalse(self.trace.exists())

        denied()
        saved.chmod(0o600)
        self.log.parent.chmod(0o775)
        denied()
        self.log.parent.chmod(0o700)
        saved.parent.chmod(0o755)
        denied()
        saved.parent.chmod(0o700)
        target = saved.rename(self.log.parent / "target")
        saved.symlink_to(target)
        denied()
        saved.unlink()
        target.rename(saved)
        directory = saved.parent.rename(self.log.parent / "directory")
        saved.parent.symlink_to(directory)
        denied()

    def test_github_environment_tokens_are_used_without_prompting(self):
        self.mock_release()
        for key in ("GH_TOKEN", "GITHUB_TOKEN"):
            self.invoke(
                "--latest-release",
                "lab/app",
                REQUIRE_TOKEN="1",
                **{key: "fixture-release-token"},
            )
            self.assertNotIn("fixture-release-token", self.error)
            self.assertFalse((self.log.parent / ".home-platform").exists())

    def test_github_failures_preserve_the_actual_error(self):
        gh = self.log.with_name("gh")
        gh.write_text("""#!/usr/bin/env bash
echo "workflow lookup denied" >&2
exit 1
""")
        gh.chmod(0o755)
        self.assertFalse(self.invoke("--latest-release", "lab/app", success=False))
        self.assertIn("GH_TOKEN", self.error)
        self.assertNotIn("Malformed application release data", self.error)
        self.assertIn("workflow lookup denied", self.error)
        self.assertFalse(self.trace.exists())
        self.assertFalse(self.log.with_suffix(".applied").exists())

    def mock_release(self):
        self.env["CHECK_DIGEST"] = "sha256:" + "b" * 64
        self.env["DECLARATION"] = "components: {web: {}}"
        self.events = self.log.with_name("events")
        sleep = self.log.with_name("sleep")
        sleep.write_text(
            '#!/usr/bin/env bash\n[[ $1 == 15 ]]\necho waiting >> "$HOME/events"\n'
        )
        sleep.chmod(0o755)
        gh = self.log.with_name("gh")
        gh.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args[0] == "auth":
    Path(os.environ["HOME"], "actions").touch()
    sys.exit(1)
assert "fixture-release-token" not in args
assert os.getenv("GH_HOST") == "github.com"
assert os.getenv("GH_PROMPT_DISABLED") == "1"
if os.getenv("REQUIRE_TOKEN") and os.getenv("GH_TOKEN") != "fixture-release-token":
    sys.exit("Bad credentials")
sha = "a" * 40
workflow = "repos/lab/app/actions/workflows/publish-images.yml"
query = workflow + "/runs?branch=main&event=workflow_dispatch"
target = "&head_sha=" + sha
run = {"id":12, "run_attempt":1, "head_sha":sha, "html_url":"sample", "head_branch":"main",
       "event":"workflow_dispatch", "status":"completed", "conclusion":"success"}
events = Path(os.environ["HOME"], "events")
def log(event):
    with events.open("a") as out:
        print(event, file=out)
prior = os.getenv("PRIOR", "success")
if args == ["api", "repos/lab/app/git/ref/heads/main", "--jq", ".object.sha"]:
    log("main")
    print(sha)
elif args == ["api", query + ("" if "VALUES_SHA" in os.environ or os.getenv("LOCAL_VALUES") else target) + "&status=success&per_page=1"]:
    log("lookup")
    if prior == "denied":
        sys.exit(1)
    runs = [] if prior in ("absent", "active", "finished") else [run | {"id":11 if prior != "success" else 12}]
    print(json.dumps({"workflow_runs":runs, "total_count":len(runs)}))
elif args == ["api", f"repos/lab/app/actions/runs/{12 if prior == 'success' else 11}/artifacts?name=release-manifest"]:
    log("artifact")
    artifacts = [] if prior == "missing" else [{"name":"release-manifest", "expired":prior == "expired"}]
    print(json.dumps({"artifacts":artifacts, "total_count":len(artifacts)}))
elif args == ["api", query + target + "&per_page=100"]:
    log("active")
    runs = [run | {"id":10, "conclusion":"failure"}]
    if prior == "active":
        runs.append(run | {"status":"queued", "conclusion":None})
    if prior in ("expired", "missing", "finished"):
        runs.append(run | {"id":12 if prior == "finished" else 11})
    print(json.dumps({"workflow_runs":runs, "total_count":len(runs)}))
elif args == ["api", workflow + "/dispatches", "-X", "POST", "-H", "X-GitHub-Api-Version: 2026-03-10", "-f", "ref=main", "--jq", ".workflow_run_id"]:
    log("dispatch")
    if os.getenv("DENY_DISPATCH"):
        sys.exit(1)
    print(12)
elif args == ["api", "repos/lab/app/actions/runs/12"]:
    assert not Path(os.environ["TRACE"]).exists()
    if prior != "finished" and "poll" not in events.read_text():
        run.update(status="in_progress", conclusion=None)
    else:
        run.update(conclusion=os.getenv("CONCLUSION", "success"), head_sha=os.getenv("PUBLISHED_SHA", sha))
    log("poll")
    print(json.dumps(run))
elif args[:2] == ["api", "repos/lab/app/contents/" + os.getenv("ICON_PATH", "platform-icon.png") + "?ref=" + os.getenv("VALUES_SHA", sha)]:
    import base64
    assert "--include" in args
    status = os.getenv("ICON_STATUS", "404")
    if status == "offline":
        sys.exit(1)
    print("HTTP/2 " + status + "\\r\\nContent-Type: application/json\\r\\n\\r\\n", end="")
    if status != "200":
        sys.exit(1)
    data = os.environ["CHECK_ICON"]
    print(json.dumps({"type":"file", "encoding":"base64", "size":len(base64.b64decode(data)),
        "path":os.getenv("ICON_PATH", "platform-icon.png"), "content":data[:40] + "\\n" + data[40:]}))
elif args[:3] == ["run", "download", "12"]:
    log("download")
    if os.getenv("ACTIVATE_DURING_DOWNLOAD"):
        Path(os.environ["LOG"] + ".active").touch()
    folder = Path(args[args.index("--dir") + 1])
    folder.mkdir()
    image = {"repository":"ghcr.io/lab/app/web","digest":os.environ["CHECK_DIGEST"]}
    (folder / "release.json").write_text(json.dumps({
        "schemaVersion":1, "release":"run-12-1", "source":{"repository":"lab/app","sha":sha},
        "components":{"web":image},
    }))
elif args[:2] == ["api", "repos/lab/app/commits/" + os.getenv("ENCODED_REF", "")]:
    assert args[2:] == ["--jq", ".sha"]
    Path(os.environ["LOG"] + ".resolved").touch(exist_ok=False)
    print(os.environ["VALUES_SHA"])
    sys.exit(int(os.getenv("FAIL_LOOKUP", "0")))
elif args[:2] == ["api", "repos/lab/app/contents/platform-values.yaml?ref=" + os.getenv("VALUES_SHA", sha)]:
    Path(os.environ["LOG"] + ".fetched").touch()
    print(os.environ["DECLARATION"])
else:
    sys.exit(2)
""")
        gh.chmod(0o755)

    def test_publication_finishes_before_release_and_reuses_matching_images(self):
        self.mock_release()
        for prior in ("success", "absent", "expired", "missing", "active", "finished"):
            with self.subTest(prior=prior):
                self.events.unlink(missing_ok=True)
                (closed,) = self.invoke(
                    "register", "--latest-release", "lab/app", PRIOR=prior
                )
                self.assertIn("gateway.routesEnabled=false", closed)
                expected = ["main", "lookup"]
                if prior in ("success", "expired", "missing"):
                    expected.append("artifact")
                if prior != "success":
                    expected.append("active")
                    if prior not in ("active", "finished"):
                        expected.append("dispatch")
                    if prior != "finished":
                        expected.extend(["poll", "waiting"])
                    expected.append("poll")
                self.assertEqual(
                    self.events.read_text().splitlines(), [*expected, "download"]
                )

    def test_publication_timeout_does_not_release_or_redispatch(self):
        self.mock_release()
        clock = self.log.with_name("clock")
        clock.write_text("sleep() { SECONDS=$((SECONDS + 3600)); }\n")
        self.assertFalse(
            self.invoke(
                "--latest-release",
                "lab/app",
                success=False,
                PRIOR="absent",
                BASH_ENV=str(clock),
            )
        )
        self.assertIn("Timed out", self.error)
        self.assertFalse(self.trace.exists())
        self.assertEqual(
            self.events.read_text().splitlines(),
            ["main", "lookup", "active", "dispatch", "poll"],
        )

    def test_publication_failures_stop_before_chart_pull_or_cluster_changes(self):
        self.mock_release()
        for env in (
            {"PRIOR": "denied"},
            {"DENY_DISPATCH": "1"},
            {"CONCLUSION": "failure"},
            {"CONCLUSION": "cancelled"},
            {"PUBLISHED_SHA": "f" * 40},
        ):
            with self.subTest(env=env):
                self.events.unlink(missing_ok=True)
                self.assertFalse(
                    self.invoke(
                        "--latest-release",
                        "lab/app",
                        success=False,
                        **({"PRIOR": "absent"} | env),
                    )
                )
                self.assertFalse(self.trace.exists())
                events = self.events.read_text()
                self.assertNotIn("download", events)
                self.assertEqual(events.count("dispatch"), 0 if "PRIOR" in env else 1)
                if "DENY_DISPATCH" in env:
                    self.assertIn("Actions write", self.error)

    def test_release_icon_uses_the_values_commit_and_only_implicit_404_is_optional(
        self,
    ):
        self.mock_release()
        args = ("--latest-release", "lab/app")
        declaration = "components: {web: {}}\ngateway: {icon: ./assets/mark.png}"
        self.invoke(*args, ICON_STATUS="200", CHECK_ICON=ICON)
        self.invoke(
            *args,
            DECLARATION=declaration,
            ICON_PATH="assets/mark.png",
            ICON_STATUS="200",
            CHECK_ICON=ICON,
        )
        self.invoke(*args, ICON_STATUS="404")
        self.assertFalse(
            self.invoke(
                *args,
                success=False,
                DECLARATION=declaration,
                ICON_PATH="assets/mark.png",
                ICON_STATUS="404",
            )
        )
        for status in ("403", "500", "offline"):
            self.assertFalse(self.invoke(*args, success=False, ICON_STATUS=status))
            self.assertFalse(self.helm_calls("list"))
            self.assertIn("gateway.icon", self.error)

    def test_latest_release_checks_exact_components_before_applying_images(self):
        self.mock_release()
        args = ("--latest-release", "lab/app")
        for components in ("{}", "{web: {}, api: {}}", "{api: {}}"):
            declaration = (
                "registryPullSecret: {enabled: true}\ncomponents: " + components
            )
            self.assertFalse(self.invoke(*args, success=False, DECLARATION=declaration))
            self.assertFalse(self.log.with_suffix(".applied").exists())
        closed, opened = self.invoke(*args)
        self.assertIn("gateway.routesEnabled=false", closed)
        self.assertFalse(Path(closed[closed.index("-f") + 1]).exists())
        self.assertNotIn("-f", opened)
        self.assertIn("--reset-then-reuse-values", opened)

        # An activation during the download must not be undone by registration.
        self.assertFalse(
            self.invoke(
                "register",
                *args,
                success=False,
                STATUS="deployed",
                ACTIVATE_DURING_DOWNLOAD="1",
                DECLARATION="registryPullSecret: {enabled: true}\ncomponents: {web: {}}",
                REGISTRY_STATE="kubernetes.io/dockerconfigjson present",
            )
        )
        self.assertTrue(self.log.with_suffix(".active").exists())
        self.assertFalse(self.log.with_suffix(".applied").exists())

    def test_latest_release_uses_reviewed_local_values_without_fetching_them(self):
        self.mock_release()
        self.env["LOCAL_VALUES"] = "1"
        local = self.values.with_name("reviewed values.yaml")
        declaration = "components: {web: {image: {repository: ignored}}}"
        local.write_text(declaration)
        args = ("--latest-release", "lab/app", "--values", str(local))
        (closed,) = self.invoke("register", *args, DECLARATION=declaration)
        self.assertIn("gateway.routesEnabled=false", closed)
        self.assertFalse(self.log.with_suffix(".fetched").exists())
        local.write_text("registryPullSecret: {enabled: true}\ncomponents: {api: {}}")
        self.assertFalse(self.invoke(*args, success=False))
        self.assertIn("Release components do not match", self.error)
        self.assertFalse(self.log.with_suffix(".applied").exists())
        local.write_text("")
        self.assertFalse(self.invoke(*args, success=False))
        local.unlink()
        self.assertFalse(self.invoke(*args, success=False))
        self.assertFalse(self.log.with_suffix(".fetched").exists())

    def test_latest_release_can_pin_values_to_a_different_commit(self):
        self.mock_release()
        sha = "c" * 40
        args = ("--values-ref", sha, "--latest-release", "lab/app")
        closed, opened = self.invoke("deploy", *args, VALUES_SHA=sha)
        self.assertTrue(self.log.with_suffix(".fetched").exists())
        self.assertIn("gateway.routesEnabled=false", closed)
        self.assertIn("--reset-then-reuse-values", opened)
        self.assertNotIn("-f", opened)
        self.assertFalse(
            self.invoke(*args, success=False, VALUES_SHA=sha, DECLARATION="")
        )
        self.assertFalse(self.invoke(*args, success=False, VALUES_SHA="d" * 40))

    def test_latest_release_resolves_each_named_ref_once_before_fetching(self):
        self.mock_release()
        sha = "d" * 40
        for name, encoded in (
            ("main", "main"),
            ("feature/foo", "feature%2Ffoo"),
            ("v1.2.3", "v1.2.3"),
            ("heads/release/foo", "heads%2Frelease%2Ffoo"),
            ("tags/v1.2.3", "tags%2Fv1.2.3"),
        ):
            with self.subTest(name=name):
                (closed,) = self.invoke(
                    "register",
                    "--latest-release",
                    "lab/app",
                    "--values-ref",
                    name,
                    ENCODED_REF=encoded,
                    VALUES_SHA=sha,
                )
                self.log.with_suffix(".resolved").unlink()
                self.log.with_suffix(".fetched").unlink()
                self.assertIn(sha, self.output)
                self.assertIn("gateway.routesEnabled=false", closed)

    def test_latest_release_never_falls_back_after_a_bad_ref_lookup(self):
        self.mock_release()
        args = ("--latest-release", "lab/app", "--values-ref", "main")
        for sha, status in (("", "0"), ("main", "0"), ("A" * 40, "0"), ("d" * 40, "1")):
            with self.subTest(sha=sha):
                self.assertFalse(
                    self.invoke(
                        *args,
                        success=False,
                        ENCODED_REF="main",
                        VALUES_SHA=sha,
                        FAIL_LOOKUP=status,
                    )
                )
                self.log.with_suffix(".resolved").unlink()
                self.assertFalse(self.log.with_suffix(".fetched").exists())
                self.assertFalse(self.helm_calls("list"))

    def test_latest_release_rejects_conflicting_or_invalid_values(self):
        self.mock_release()
        release = ("--latest-release", "lab/app")
        local = ("--values", str(self.values))
        ref = ("--values-ref", "c" * 40)
        for args in (
            ref,
            (*release, *ref, *local),
            (*release, "--values", ""),
            (*release, "--overrides", str(self.values)),
            (*release, *local, "--overrides", str(self.values)),
            ("activate", *release, *local),
            ("activate", *release, *ref),
            (*release, "--values-ref", ""),
            (*release, "--values-ref", "../main"),
            (*release, "--values-ref", "main?ref=other"),
        ):
            with self.subTest(args=args):
                self.assertFalse(self.invoke(*args, success=False))
                self.assertFalse(self.trace.exists())
        for args in (release, (*release, *ref)):
            self.assertFalse(
                self.invoke(*args, success=False, APP_VALUES_FILE=str(self.values))
            )
            self.assertFalse(self.trace.exists())

    def test_failed_registration_stops_deployment(self):
        (closed,) = self.invoke(success=False, FAIL_UPGRADE="1")
        self.assertIn("gateway.routesEnabled=false", closed)
        self.assertIn("gateway.policyConfigured=false", closed)

    def test_old_active_routes_require_explicit_closed_registration(self):
        old = {"STATUS": "deployed", "ACTIVE": "true", "OLD_ROUTES": "1"}
        for mode in ("register", "activate", "deploy"):
            self.assertFalse(self.invoke(mode, success=False, **old))
            self.assertIn("--allow-route-downtime", self.error)
        (closed,) = self.invoke("register", "--allow-route-downtime", **old)
        self.assertIn("gateway.routesEnabled=false", closed)
        self.assertIn("--reset-values", closed)

    def test_updates_preserve_routes_unless_explicitly_restaged(self):
        active = {"STATUS": "deployed", "ACTIVE": "true"}
        self.assertFalse(self.invoke("register", success=False, **active))
        (opened,) = self.invoke(**active)
        self.assertIn("gateway.routesEnabled=true", opened)
        self.assertIn("gateway.automaticReconciliation=true", opened)
        closed, opened = self.invoke(ALLOW_ROUTE_DOWNTIME="true", **active)
        self.assertIn("gateway.routesEnabled=false", closed)
        self.assertIn("gateway.routesEnabled=true", opened)

    def test_invalid_inputs_and_pending_release_cannot_mutate(self):
        for name in ["", "../bad", "platform", "kube-system", "a" * 49]:
            self.assertFalse(self.invoke(success=False, APP_NAME=name))
        self.assertFalse(self.invoke(success=False, STATUS="pending-upgrade"))
        self.assertFalse(self.invoke(success=False, APP_OVERRIDES_FILE="missing"))
        self.assertFalse(self.invoke(success=False, ALLOW_ROUTE_DOWNTIME="yes"))

    def test_register_only_and_non_sibling_values(self):
        alternate = self.values.with_name("reviewed values.yaml")
        self.values.rename(alternate)
        (closed,) = self.invoke("register", APP_VALUES_FILE=str(alternate))
        self.assertIn(str(alternate), closed)
        self.assertIn("gateway.routesEnabled=false", closed)

    def test_failed_release_recovery_requires_explicit_restage(self):
        self.assertFalse(self.invoke(success=False, STATUS="failed"))
        closed, opened = self.invoke(STATUS="failed", ALLOW_ROUTE_DOWNTIME="true")
        self.assertIn("gateway.routesEnabled=true", opened)
        self.assertIn("gateway.routesEnabled=false", closed)

    def test_missing_or_ambiguous_portal_never_upgrades(self):
        for portal in (
            "{}",
            self.portal(),
            self.portal("one.example.ts.net", "two.example.ts.net"),
            self.portal("host.example.ts.net", controller="other"),
            self.portal("host.example.ts.net,other=true"),
            self.portal("host.example.ts.net/app"),
            self.portal("host.example.com"),
        ):
            with self.subTest(portal=portal):
                self.assertFalse(self.invoke(success=False, PORTAL=portal))
        self.assertFalse(self.invoke(success=False, FAIL_PORTAL="1"))

    def test_changed_host_requires_new_closed_registration(self):
        migration = {
            "STATUS": "deployed",
            "PORTAL": self.portal("new.example.ts.net"),
        }
        self.assertFalse(self.invoke("activate", success=False, **migration))
        self.assertFalse(self.invoke(success=False, ACTIVE="true", **migration))
        (closed,) = self.invoke(
            "register", ACTIVE="true", ALLOW_ROUTE_DOWNTIME="true", **migration
        )
        self.assertIn("gateway.origin=https://new.example.ts.net", closed)
        self.assertIn("gateway.routesEnabled=false", closed)
