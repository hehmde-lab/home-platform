import json
import pathlib
import urllib.parse
import copy
import hashlib
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ReconcilerHookTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.chart = pathlib.Path(self.temp.name) / "chart"
        shutil.copytree(ROOT / "helm/application", self.chart)
        registration = self.chart / "templates/gateway-registration.yaml"
        registration.write_text(
            registration.read_text(encoding="utf-8").replace(
                '{{- include "application.requireRegistrationPlatform" . }}', ""
            ),
            encoding="utf-8",
        )
        helper = self.chart / "templates/_gateway.tpl"
        helper.write_text(
            helper.read_text().replace(
                'lookup "networking.k8s.io/v1" "Ingress" "platform" "platform-authentik-portal"',
                'dict "spec" (dict "ingressClassName" "traefik" "rules" (list (dict "host" "lab.tail123.ts.net")))',
            )
        )
        job = self.chart / "templates/gateway-reconcile-job.yaml"
        job.write_text(
            job.read_text(encoding="utf-8").replace(
                '{{- include "application.requireReconcilerPlatform" . }}', ""
            ),
            encoding="utf-8",
        )

    def render(self, *flags):
        return subprocess.run(
            [
                "helm",
                "template",
                "gugum",
                str(self.chart),
                "-n",
                "gugum",
                "--set",
                "gateway.origin=https://lab.tail123.ts.net",
                "--set",
                "infrastructure.useNameConventions=true",
                "--set-json",
                'components={"web":{},"svc":{}}',
                "--set-json",
                'gateway.routes=[{"component":"web","type":"ui"}]',
                *flags,
            ],
            capture_output=True,
            text=True,
        )

    def test_automatic_registration_rejects_unrelated_tailnet(self):
        result = self.render(
            "--set",
            "gateway.registration.enabled=true,gateway.automaticReconciliation=true,gateway.origin=https://app.other.ts.net",
        )
        self.assertIn("shared portal host", result.stderr)

    def test_registration_hook_is_restricted_and_hash_bound(self):
        result = self.render(
            "--set",
            "gateway.registration.enabled=true",
            "--set",
            "gateway.automaticReconciliation=true",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        objects = [o for o in yaml.safe_load_all(result.stdout) if o]
        job = next(
            o
            for o in objects
            if o["kind"] == "Job"
            and o["metadata"]["name"] == "platform-authentik-reconcile"
        )
        self.assertEqual(job["metadata"]["namespace"], "platform")
        self.assertEqual(
            job["metadata"]["annotations"]["helm.sh/hook"], "post-install,post-upgrade"
        )
        pod = job["spec"]["template"]["spec"]
        self.assertEqual(pod["serviceAccountName"], "platform-authentik-reconciler")
        self.assertEqual(pod["containers"][0]["volumeMounts"][1]["readOnly"], True)
        self.assertIn("--blueprint-sha256", pod["containers"][0]["args"])
        self.assertIn("--revision", pod["containers"][0]["args"])
        self.assertIn("@sha256:", pod["containers"][0]["image"])

    def test_launch_matches_registration_and_hook(self):
        def launch(routes):
            result = self.render(
                "--set",
                "gateway.registration.enabled=true,gateway.automaticReconciliation=true",
                "--set",
                "gateway.basePath=/portal",
                "--set-json",
                "gateway.routes=" + json.dumps(routes),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            docs = {
                doc["metadata"]["name"]: doc
                for doc in yaml.safe_load_all(result.stdout)
                if doc
            }
            blueprint = docs["platform-application-registration"]["data"][
                "application.yaml"
            ]
            hook = docs["platform-authentik-reconcile"]["spec"]["template"]["spec"]
            args = hook["containers"][0]["args"]
            self.assertEqual(
                args[args.index("--blueprint-sha256") + 1],
                hashlib.sha256(blueprint.encode()).hexdigest(),
            )
            return blueprint, args

        def ui(path):
            return {"path": path, "type": "ui", "component": "web"}

        def api(path):
            return {"path": path, "type": "api", "component": "svc"}

        # A non-launch change must invalidate the blueprint too.
        self.assertNotEqual(
            launch([ui("/"), api("/api")])[0],
            launch([ui("/"), {**api("/api"), "targetPath": "/internal"}])[0],
        )
        origin = "https://lab.tail123.ts.net"
        for paths, path, is_api in (
            (
                [api("/data"), ui("/reports/weekly"), ui("/latest")],
                "/reports/weekly",
                False,
            ),
            ([ui("/reports"), api("/")], "/", True),
            ([api("/v2/data"), api("/v1")], "/v2/data", True),
            ([ui("/api")], "/api", False),
            ([{"type": "api", "component": "svc", "targetPath": "/api"}], "/", True),
            ([ui("/")], "/", False),
        ):
            with self.subTest(paths=paths):
                blueprint, args = launch(paths)
                self.assertEqual(args[args.index("--base-path") + 1], "/portal")
                self.assertEqual(args[args.index("--launch-path") + 1], path)
                self.assertEqual("--api-only" in args, is_api)
                url = origin + "/portal" + ("" if is_api and path == "/" else path)
                if is_api:
                    url = (
                        origin
                        + "/outpost.goauthentik.io/start?rd="
                        + urllib.parse.quote(url, safe="")
                    )
                self.assertIn(f'meta_launch_url: "{url}"', blueprint)

    def test_automatic_mode_fails_closed_without_registration(self):
        self.assertNotEqual(
            self.render("--set", "gateway.automaticReconciliation=true").returncode, 0
        )

    def test_activation_fails_without_installed_guards(self):
        result = self.render(
            "--set",
            "gateway.registration.enabled=true",
            "--set",
            "gateway.automaticReconciliation=true",
            "--set",
            "gateway.routesEnabled=true",
            "--set",
            "gateway.policyConfigured=true",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("installed platform registration guard", result.stderr)

    def test_evidence_rejects_stale_revision_slot_and_pending(self):
        directory = pathlib.Path(self.temp.name) / "evidence"
        (directory / "templates").mkdir(parents=True)
        (directory / "Chart.yaml").write_text(
            "apiVersion: v2\nname: evidence\nversion: 0.1.0\n"
        )
        shutil.copy(
            ROOT / "helm/application/templates/_gateway-evidence.tpl",
            directory / "templates/_gateway-evidence.tpl",
        )
        (directory / "templates/test.yaml").write_text(
            '{{ include "application.verifyReconcilerEvidence" .Values }}\napiVersion: v1\nkind: ConfigMap\nmetadata: {name: okay}\n'
        )
        args = {
            "slot": {"metadata": {"uid": "uid", "resourceVersion": "10"}},
            "revision": 4,
            "codeSha256": "198a870fec16782aa876ff6148624d20ac51ad69605c1da56899cf0b2293691f",
            "sha256": "a" * 64,
            "slug": "gugum",
            "origin": "https://a.ts.net",
            "release": "gugum",
            "namespace": "gugum",
        }
        args["evidence"] = {
            "data": {
                "state": "verified",
                "sha256": "a" * 64,
                "slug": "gugum",
                "origin": "https://a.ts.net",
                "slot-uid": "uid",
                "slot-resource-version": "10",
                "release": "gugum",
                "namespace": "gugum",
                "revision": "3",
            }
        }
        args["evidence"]["data"].update(
            {
                "code-sha256": args["codeSha256"],
                "provider-id": "42",
                "outpost-id": "01234567-89ab-cdef-0123-456789abcdef",
            }
        )
        values = directory / "test-values.yaml"

        def render(v):
            values.write_text(yaml.safe_dump(v), encoding="utf-8")
            return subprocess.run(
                ["helm", "template", "test", str(directory), "-f", str(values)],
                capture_output=True,
                text=True,
            )

        self.assertEqual(render(args).returncode, 0)
        for key, value in (
            ("state", "pending"),
            ("revision", "2"),
            ("slot-uid", "other"),
            ("slot-resource-version", "9"),
            ("sha256", "b" * 64),
            ("code-sha256", "0" * 64),
            ("provider-id", ""),
        ):
            altered = copy.deepcopy(args)
            altered["evidence"]["data"][key] = value
            self.assertNotEqual(render(altered).returncode, 0, key)
        old = copy.deepcopy(args)
        old["evidence"]["data"].pop("code-sha256")
        old["evidence"]["data"].update(
            {"runner-sha256": "a" * 64, "verifier-sha256": "b" * 64}
        )
        self.assertNotEqual(render(old).returncode, 0)

    def test_expected_policy_snapshot_and_code_hashes_match_platform(self):
        platform = (
            ROOT / "helm/home-platform/templates/identity-reconciler-admission.yaml"
        ).read_text(encoding="utf-8")
        inner = platform.split("\n", 1)[1].rsplit("{{- end }}", 1)[0]
        snapshot = (
            ROOT / "helm/application/templates/_gateway-reconciler-policies.tpl"
        ).read_text(encoding="utf-8")
        self.assertEqual(
            snapshot,
            '{{- define "application.expectedReconcilerPolicies" -}}\n'
            + inner
            + "\n{{- end -}}\n",
        )
        checks = (
            ROOT / "helm/application/templates/_gateway-reconciler-checks.tpl"
        ).read_text(encoding="utf-8")
        for name in ("authentik_gateway.py",):
            code = (
                (ROOT / "helm/home-platform/files" / name)
                .read_text(encoding="utf-8")
                .rstrip("\n")
            )
            self.assertIn(hashlib.sha256(code.encode()).hexdigest(), checks)

    def test_platform_checks_reject_tampering(self):
        directory = pathlib.Path(self.temp.name) / "platform-check"
        (directory / "templates").mkdir(parents=True)
        (directory / "Chart.yaml").write_text(
            "apiVersion: v2\nname: checks\nversion: 0.1.0\n"
        )
        for filename in ("_gateway-guards.tpl", "_gateway-reconciler-policies.tpl"):
            shutil.copy(
                ROOT / "helm/application/templates" / filename,
                directory / "templates" / filename,
            )
        test_template = directory / "templates/test.yaml"
        test_template.write_text(
            '{{ include "application.expectedReconcilerPolicies" . }}'
        )
        result = subprocess.run(
            ["helm", "template", "test", str(directory)],
            capture_output=True,
            text=True,
            check=True,
        )
        resources = [r for r in yaml.safe_load_all(result.stdout) if r]
        policies = {
            r["metadata"]["name"]: r
            for r in resources
            if r["kind"] == "ValidatingAdmissionPolicy"
        }
        bindings = {
            r["metadata"]["name"]: r
            for r in resources
            if r["kind"] == "ValidatingAdmissionPolicyBinding"
        }
        checks = (
            ROOT / "helm/application/templates/_gateway-reconciler-checks.tpl"
        ).read_text(encoding="utf-8")
        for old, new in {
            'lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicy" "" $name': "index $.Values.policies $name",
            'lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicyBinding" "" $name': "index $.Values.bindings $name",
            'lookup "v1" "ConfigMap" "platform" "platform-authentik-reconciler-code"': ".Values.code",
            'lookup "v1" "ServiceAccount" "platform" "platform-authentik-reconciler"': ".Values.sa",
            'lookup "rbac.authorization.k8s.io/v1" "Role" "platform" "platform-authentik-reconciler"': ".Values.role",
            'lookup "rbac.authorization.k8s.io/v1" "RoleBinding" "platform" "platform-authentik-reconciler"': ".Values.roleBinding",
        }.items():
            self.assertIn(old, checks)
            checks = checks.replace(old, new)
        (directory / "templates/_checks.tpl").write_text(checks, encoding="utf-8")
        test_template.write_text(
            '{{ include "application.requireReconcilerPlatform" . }}\napiVersion: v1\nkind: ConfigMap\nmetadata: {name: okay}\n'
        )
        files = ROOT / "helm/home-platform/files"
        values = {
            "policies": policies,
            "bindings": bindings,
            "code": {
                "data": {
                    n: (files / n).read_text(encoding="utf-8").rstrip("\n")
                    for n in ("authentik_gateway.py",)
                }
            },
            "sa": {"automountServiceAccountToken": False},
            "role": {
                "rules": [
                    {
                        "apiGroups": [""],
                        "resources": ["configmaps"],
                        "resourceNames": [
                            "platform-application-registration",
                            "platform-authentik-outpost-writer-lock",
                            "platform-authentik-reconciler-evidence",
                        ],
                        "verbs": ["get"],
                    },
                    {
                        "apiGroups": [""],
                        "resources": ["configmaps"],
                        "verbs": ["create"],
                    },
                    {
                        "apiGroups": [""],
                        "resources": ["configmaps"],
                        "resourceNames": ["platform-authentik-outpost-writer-lock"],
                        "verbs": ["delete"],
                    },
                    {
                        "apiGroups": [""],
                        "resources": ["configmaps"],
                        "resourceNames": ["platform-authentik-reconciler-evidence"],
                        "verbs": ["update"],
                    },
                ]
            },
            "roleBinding": {
                "roleRef": {
                    "apiGroup": "rbac.authorization.k8s.io",
                    "kind": "Role",
                    "name": "platform-authentik-reconciler",
                },
                "subjects": [
                    {
                        "kind": "ServiceAccount",
                        "name": "platform-authentik-reconciler",
                        "namespace": "platform",
                    }
                ],
            },
        }
        path = directory / "test-values.yaml"

        def render(v):
            path.write_text(yaml.safe_dump(v), encoding="utf-8")
            return subprocess.run(
                ["helm", "template", "test", str(directory), "-f", str(path)],
                capture_output=True,
                text=True,
            )

        result = render(values)
        self.assertEqual(result.returncode, 0, result.stderr)
        modified = copy.deepcopy(values)
        modified["code"]["data"]["authentik_gateway.py"] += "# altered"
        self.assertNotEqual(render(modified).returncode, 0)
        modified = copy.deepcopy(values)
        modified["code"]["binaryData"] = {"extra.py": "eA=="}
        self.assertNotEqual(render(modified).returncode, 0)
        modified = copy.deepcopy(values)
        modified["role"]["rules"][0]["verbs"].append("update")
        self.assertNotEqual(render(modified).returncode, 0)
        modified = copy.deepcopy(values)
        modified["policies"]["platform-protect-authentik-reconciler"]["spec"][
            "validations"
        ][0]["expression"] = "true"
        self.assertNotEqual(render(modified).returncode, 0)
        modified = copy.deepcopy(values)
        modified["bindings"]["platform-protect-authentik-reconciler"]["spec"][
            "validationActions"
        ] = ["Warn"]
        self.assertNotEqual(render(modified).returncode, 0)
