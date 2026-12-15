import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/setup-application.sh"
ORIGIN = "https://portal.sample.ts.net"


class ApplicationSetupTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.script = root / "platform/scripts/setup-application.sh"
        self.script.parent.mkdir(parents=True)
        shutil.copy(SCRIPT, self.script)
        for helper in ("application-release.py", "platform-credentials.sh"):
            shutil.copy(SCRIPT.with_name(helper), self.script.parent)
        chart = self.script.parents[1] / "helm/application"
        chart.mkdir(parents=True)
        shutil.copy(SCRIPT.parents[1] / "helm/application/values.yaml", chart)
        self.values = root / "sample/platform-values.yaml"
        self.values.parent.mkdir()
        self.values.write_text("{}")
        self.log = root / "upgrades"
        kubectl = root / "kubectl"
        kubectl.write_text("""#!/usr/bin/env python3
import os, sys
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
        helm.write_text("""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if args[0] == "template":
    os.execv(os.environ["HELM"], ["helm", *args])
elif args[0] == "list":
    status = os.getenv("STATUS")
    print(json.dumps([{"name":"sample", "status":status, "chart":"application-0.1.0"}] if status else []))
elif args[0] == "get":
    active = os.getenv("ACTIVE") == "true" or os.path.exists(os.environ["LOG"] + ".active")
    print(json.dumps({"gateway":{"origin":os.environ["OLD_ORIGIN"],"routes":{"enabled":active}}}))
elif args[0] == "upgrade":
    if os.getenv("CHECK_DIGEST") and "--install" in args:
        values, overrides = [args[i + 1] for i, arg in enumerate(args) if arg == "-f"]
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
            "APP_NAME": "sample",
            "PORTAL": self.portal("portal.sample.ts.net"),
            "OLD_ORIGIN": ORIGIN,
            "LOG": str(self.log),
            "HELM": shutil.which("helm"),
            "SECRET_LOG": str(root / "secret-log"),
            "PATH": f"{root}:{os.environ['PATH']}",
        }

    @staticmethod
    def portal(*hosts, controller="traefik"):
        rules = [{"host": host} for host in hosts]
        return json.dumps({"spec": {"ingressClassName": controller, "rules": rules}})

    def invoke(self, *args, success=True, **env):
        result = subprocess.run(
            [self.script, *args],
            env=self.env | env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode == 0, success, result.stderr)
        if not self.log.exists():
            return []
        upgrades = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.log.unlink()
        return upgrades

    def test_deploy_waits_for_closed_registration_then_reuses_release(self):
        overrides = self.values.parent / "release inputs.yaml"
        overrides.write_text("{}")
        closed, opened = self.invoke(APP_OVERRIDES_FILE=str(overrides))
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
        self.assertIn("gateway.routes.enabled=false", closed)
        self.assertIn("gateway.policyConfigured=false", closed)
        self.assertIn("--reset-then-reuse-values", opened)
        self.assertNotIn("-f", opened)
        self.assertIn("gateway.routes.enabled=true", opened)
        self.assertIn("gateway.policyConfigured=true", opened)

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
        self.assertIn("gateway.routes.enabled=false", closed)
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
        self.assertIn("gateway.routes.enabled=false", closed)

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
        self.assertIn("--reset-then-reuse-values", opened)
        self.assertIn("gateway.automaticReconciliation=true", opened)
        self.assertIn("gateway.routes.enabled=true", opened)

    def test_latest_release_checks_exact_components_before_applying_images(self):
        gh = self.log.with_name("gh")
        gh.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
sha = "a" * 40
if args[:2] == ["run", "list"]:
    assert args[args.index("--repo") + 1] == "lab/app"
    assert args[args.index("--status") + 1] == "success"
    assert args[args.index("--branch") + 1] == "main"
    print(json.dumps([{"databaseId":12, "attempt":1, "headSha":sha, "url":"sample"}]))
elif args[:3] == ["run", "download", "12"]:
    if os.getenv("ACTIVATE_DURING_DOWNLOAD"):
        Path(os.environ["LOG"] + ".active").touch()
    folder = Path(args[args.index("--dir") + 1])
    folder.mkdir()
    image = {"repository":"ghcr.io/lab/app/web","digest":os.environ["CHECK_DIGEST"]}
    (folder / "release.json").write_text(json.dumps({
        "schemaVersion":1, "release":"run-12-1", "source":{"repository":"lab/app","sha":sha},
        "components":{"web":image},
    }))
elif args[:2] == ["api", "repos/lab/app/contents/platform-values.yaml?ref=" + sha]:
    print(os.environ["DECLARATION"])
else:
    sys.exit(2)
""")
        gh.chmod(0o755)
        args = ("--latest-release", "lab/app")
        env = {"CHECK_DIGEST": "sha256:" + "b" * 64}
        for components in ("{}", "{web: {}, api: {}}", "{api: {}}"):
            declaration = (
                "registryPullSecret: {enabled: true}\ncomponents: " + components
            )
            self.assertFalse(
                self.invoke(*args, success=False, DECLARATION=declaration, **env)
            )
            self.assertFalse(self.log.with_suffix(".applied").exists())
        closed, opened = self.invoke(*args, DECLARATION="components: {web: {}}", **env)
        self.assertIn("gateway.routes.enabled=false", closed)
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
                **env,
            )
        )
        self.assertTrue(self.log.with_suffix(".active").exists())
        self.assertFalse(self.log.with_suffix(".applied").exists())

    def test_failed_registration_stops_deployment(self):
        (closed,) = self.invoke(success=False, FAIL_UPGRADE="1")
        self.assertIn("gateway.routes.enabled=false", closed)
        self.assertIn("gateway.policyConfigured=false", closed)

    def test_updates_preserve_routes_unless_explicitly_restaged(self):
        active = {"STATUS": "deployed", "ACTIVE": "true"}
        self.assertFalse(self.invoke("register", success=False, **active))
        (opened,) = self.invoke(**active)
        self.assertIn("gateway.routes.enabled=true", opened)
        self.assertIn("gateway.automaticReconciliation=true", opened)
        closed, opened = self.invoke(ALLOW_ROUTE_DOWNTIME="true", **active)
        self.assertIn("gateway.routes.enabled=false", closed)
        self.assertIn("gateway.routes.enabled=true", opened)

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
        self.assertIn("gateway.routes.enabled=false", closed)

    def test_failed_release_recovery_requires_explicit_restage(self):
        self.assertFalse(self.invoke(success=False, STATUS="failed"))
        closed, opened = self.invoke(STATUS="failed", ALLOW_ROUTE_DOWNTIME="true")
        self.assertIn("gateway.routes.enabled=true", opened)
        self.assertIn("gateway.routes.enabled=false", closed)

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
        self.assertIn("gateway.routes.enabled=false", closed)
