import copy
import pathlib
import subprocess
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
CHART = ROOT / "helm/application"


class ApplicationConventionsTest(unittest.TestCase):
    def setUp(self):
        component = {
            "replicas": 1,
            "image": {"repository": "example/component", "tag": "test"},
            "service": {"port": 80, "targetPort": 8080},
        }
        self.values = {
            "nameOverride": "example",
            "components": {
                "backend": copy.deepcopy(component),
                "frontend": copy.deepcopy(component),
            },
            "infrastructure": {
                "useNameConventions": True,
                "database": {
                    "enabled": True,
                    "name": "existing_db",
                    "username": "existing_user",
                    "clientComponents": ["backend"],
                },
                "media": {
                    "enabled": True,
                    "quota": "1GB",
                    "clientComponents": ["backend", "frontend"],
                },
            },
        }

    def render(self, values, ok=True):
        p = subprocess.run(
            ["helm", "template", "release", str(CHART), "-n", "example", "-f", "-"],
            input=yaml.safe_dump(values),
            text=True,
            capture_output=True,
        )
        if not ok:
            self.assertNotEqual(p.returncode, 0)
            return p.stderr
        self.assertEqual(p.returncode, 0, p.stderr)
        return [r for r in yaml.safe_load_all(p.stdout) if r]

    def test_defaults_preserve_precise_component_access(self):
        resources = self.render(self.values)
        lookup = lambda kind, name: next(
            r for r in resources if r["kind"] == kind and r["metadata"]["name"] == name
        )
        self.assertEqual(
            lookup("ServiceAccount", "example-provisioner")["metadata"]["namespace"],
            "platform",
        )
        role = lookup("Role", "example-application-credentials")
        self.assertEqual(role["rules"][0]["resourceNames"], ["example-platform-secret"])
        policy = lookup("NetworkPolicy", "example-postgres-access")
        self.assertEqual(
            policy["spec"]["ingress"][0]["from"],
            [
                {
                    "namespaceSelector": {
                        "matchLabels": {"kubernetes.io/metadata.name": "example"}
                    },
                    "podSelector": {
                        "matchLabels": {
                            "app.kubernetes.io/name": "example",
                            "app.kubernetes.io/component": "backend",
                        }
                    },
                }
            ],
        )
        job = lookup("Job", "example-postgres-1")
        env = {
            x["name"]: x.get("value")
            for x in job["spec"]["template"]["spec"]["containers"][0]["env"]
        }
        self.assertEqual(
            (env["DATABASE"], env["USERNAME"]), ("existing_db", "existing_user")
        )
        self.assertIn(
            "example-media",
            lookup("ConfigMap", "example-silo-policy")["data"]["policy.json"],
        )

    def test_explicit_names_override_conventions(self):
        self.values["infrastructure"].update(
            {
                "name": "legacy",
                "credentialsSecretName": "old-secret",
                "provisionerServiceAccountName": "old-provisioner",
            }
        )
        self.values["infrastructure"]["media"].update(
            {"bucket": "old-bucket", "policyName": "old-policy"}
        )
        resources = self.render(self.values)
        names = {(r["kind"], r["metadata"]["name"]) for r in resources}
        self.assertIn(("Role", "legacy-application-credentials"), names)
        self.assertIn(("ServiceAccount", "old-provisioner"), names)
        role = next(r for r in resources if r["kind"] == "Role")
        self.assertEqual(role["rules"][0]["resourceNames"], ["old-secret"])
        job = next(
            r
            for r in resources
            if r["kind"] == "Job" and r["metadata"]["name"] == "legacy-silo-1"
        )
        env = {
            x["name"]: x.get("value")
            for x in job["spec"]["template"]["spec"]["containers"][0]["env"]
        }
        self.assertEqual((env["BUCKET"], env["POLICY"]), ("old-bucket", "old-policy"))

    def test_no_implicit_enablement_or_missing_identity(self):
        self.values["infrastructure"]["database"]["enabled"] = False
        self.values["infrastructure"]["media"]["enabled"] = False
        resources = self.render(self.values)
        self.assertFalse(any(r["kind"] in ("Job", "NetworkPolicy") for r in resources))
        self.values["infrastructure"]["database"]["enabled"] = True
        self.values["infrastructure"]["useNameConventions"] = False
        self.assertIn("required", self.render(self.values, ok=False))

    def test_ambiguous_or_unknown_clients_fail(self):
        data = self.values["infrastructure"]["database"]
        data["clientComponents"] = ["missing"]
        self.assertIn("existing components", self.render(self.values, ok=False))
        data["clientComponents"] = ["backend"]
        data["clientPodSelectors"] = [{"app": "anything"}]
        self.assertIn("mutually exclusive", self.render(self.values, ok=False))
        data.pop("clientPodSelectors")
        data["clientComponents"] = []
        self.assertIn(
            "must specify permitted workloads", self.render(self.values, ok=False)
        )

    def test_component_defaults_merge_and_explicit_overrides(self):
        self.values["componentDefaults"] = {
            "replicas": 3,
            "service": {"port": 90, "targetPort": 9090},
            "image": {"tag": "base"},
        }
        self.values["components"]["backend"]["replicas"] = 0
        self.values["components"]["backend"]["service"] = {"port": 91}
        self.values["components"]["backend"]["image"].pop("tag")
        resources = self.render(self.values)
        deployment = next(
            r
            for r in resources
            if r["kind"] == "Deployment" and r["metadata"]["name"] == "release-backend"
        )
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(deployment["spec"]["replicas"], 0)
        self.assertEqual(container["image"], "example/component:base")
        self.assertEqual(container["ports"][0]["containerPort"], 9090)
        service = next(
            r
            for r in resources
            if r["kind"] == "Service" and r["metadata"]["name"] == "release-backend"
        )
        self.assertEqual(service["spec"]["ports"][0]["port"], 91)

    def test_derived_images_and_configmap_bucket_follow_overrides(self):
        self.values["imageRepositoryRoot"] = "ghcr.io/example-org"
        for component in self.values["components"].values():
            component["image"].pop("repository")
        self.values["components"]["backend"]["envFrom"] = [{"configMapRef": {}}]
        self.values["applicationConfig"] = {
            "enabled": True,
            "mediaBucketKey": "BUCKET",
            "data": {"SETTING": "ok"},
        }
        self.values["infrastructure"]["media"]["bucket"] = "retained-bucket"
        resources = self.render(self.values)
        deployment = next(
            r
            for r in resources
            if r["kind"] == "Deployment" and r["metadata"]["name"] == "release-backend"
        )
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["image"], "ghcr.io/example-org/example/backend:test")
        self.assertEqual(
            container["envFrom"][0]["configMapRef"]["name"], "example-platform-contract"
        )
        config = next(
            r
            for r in resources
            if r["kind"] == "ConfigMap"
            and r["metadata"]["name"] == "example-platform-contract"
        )
        self.assertEqual(config["data"]["BUCKET"], "retained-bucket")
        self.values["applicationConfig"]["name"] = "legacy-config"
        self.values["components"]["backend"]["image"]["repository"] = (
            "ghcr.io/other/custom"
        )
        resources = self.render(self.values)
        deployment = next(
            r
            for r in resources
            if r["kind"] == "Deployment" and r["metadata"]["name"] == "release-backend"
        )
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["image"], "ghcr.io/other/custom:test")
        self.assertEqual(
            container["envFrom"][0]["configMapRef"]["name"], "legacy-config"
        )

    def test_invalid_derived_configurations_fail_closed(self):
        self.values["imageRepositoryRoot"] = "https://untrusted"
        self.values["components"]["backend"]["image"].pop("repository")
        self.assertIn("imageRepositoryRoot", self.render(self.values, ok=False))
        self.values["imageRepositoryRoot"] = "ghcr.io/example"
        self.values["applicationConfig"] = {
            "enabled": True,
            "mediaBucketKey": "BUCKET",
            "data": {"BUCKET": "different"},
        }
        self.assertIn("must not also be present", self.render(self.values, ok=False))
        self.values["applicationConfig"]["data"] = {}
        self.values["configMaps"] = {"example-platform-contract": {}}
        self.assertIn("collides", self.render(self.values, ok=False))
        self.values.pop("configMaps")
        self.values["infrastructure"]["media"]["enabled"] = False
        self.assertIn("requires enabled media", self.render(self.values, ok=False))
        self.values["applicationConfig"]["enabled"] = False
        self.values["components"]["backend"]["envFrom"] = [{"configMapRef": {}}]
        self.assertIn(
            "requires applicationConfig.enabled", self.render(self.values, ok=False)
        )

    def test_secret_references_use_convention_and_honor_explicit_override(self):
        self.values["infrastructure"]["credentialsSecretName"] = "legacy-secret"
        self.values["components"]["backend"]["env"] = [
            {"name": "DATABASE", "valueFrom": {"secretKeyRef": {"key": "PASSWORD"}}},
            {
                "name": "EXTERNAL",
                "valueFrom": {"secretKeyRef": {"name": "other-secret", "key": "TOKEN"}},
            },
            {"name": "PLAIN", "value": "value"},
        ]
        resources = self.render(self.values)
        deployment = next(
            r
            for r in resources
            if r["kind"] == "Deployment" and r["metadata"]["name"] == "release-backend"
        )
        env = deployment["spec"]["template"]["spec"]["containers"][0]["env"]
        self.assertEqual(env[0]["valueFrom"]["secretKeyRef"]["name"], "legacy-secret")
        self.assertEqual(env[1]["valueFrom"]["secretKeyRef"]["name"], "other-secret")
        self.assertEqual(env[2]["value"], "value")

    def test_opt_in_pull_secret_separate_namespace_overrides(self):
        def podspecs(resources):
            workloads = [r for r in resources if r["kind"] == "Deployment"]
            jobs = [r for r in resources if r["kind"] == "Job"]
            self.assertTrue(workloads and jobs)
            self.assertTrue(
                all(r["metadata"]["namespace"] == "example" for r in workloads)
            )
            self.assertTrue(all(r["metadata"]["namespace"] == "platform" for r in jobs))
            return (
                [r["spec"]["template"]["spec"] for r in workloads],
                [r["spec"]["template"]["spec"] for r in jobs],
            )

        workloads, jobs = podspecs(self.render(self.values))
        self.assertTrue(all("imagePullSecrets" not in p for p in workloads + jobs))
        self.values["registryPullSecret"] = {"enabled": True}
        workloads, jobs = podspecs(self.render(self.values))
        self.assertTrue(
            all(
                p["imagePullSecrets"] == [{"name": "ghcr-pull"}]
                for p in workloads + jobs
            )
        )
        self.values["registryPullSecret"]["name"] = "private-registry"
        self.values["imagePullSecrets"] = []
        self.values["platform"] = {"imagePullSecrets": [{"name": "platform-only"}]}
        workloads, jobs = podspecs(self.render(self.values))
        self.assertTrue(all("imagePullSecrets" not in p for p in workloads))
        self.assertTrue(
            all(p["imagePullSecrets"] == [{"name": "platform-only"}] for p in jobs)
        )
        self.values["imagePullSecrets"] = [{"name": "application-only"}]
        self.values["platform"]["imagePullSecrets"] = []
        workloads, jobs = podspecs(self.render(self.values))
        self.assertTrue(
            all(
                p["imagePullSecrets"] == [{"name": "application-only"}]
                for p in workloads
            )
        )
        self.assertTrue(all("imagePullSecrets" not in p for p in jobs))
        self.values.pop("imagePullSecrets")
        self.values.pop("platform")
        workloads, jobs = podspecs(self.render(self.values))
        self.assertTrue(
            all(
                p["imagePullSecrets"] == [{"name": "private-registry"}]
                for p in workloads + jobs
            )
        )
        for invalid in ("invalid/secret", "invalid..secret", "a" * 64):
            self.values["registryPullSecret"]["name"] = invalid
            self.assertIn(
                "invalid registryPullSecret.name", self.render(self.values, ok=False)
            )

    def test_shared_security_context_and_override(self):
        self.values["containerSecurityContext"] = {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
            "seccompProfile": {"type": "RuntimeDefault"},
        }
        self.values["components"]["frontend"]["securityContext"] = {"runAsUser": 101}
        expected = self.values["containerSecurityContext"] | {"runAsNonRoot": True}
        resources = self.render(self.values)
        deployment = lambda name: next(
            r
            for r in resources
            if r["kind"] == "Deployment" and r["metadata"]["name"] == name
        )
        self.assertEqual(
            deployment("release-backend")["spec"]["template"]["spec"]["containers"][0][
                "securityContext"
            ],
            expected,
        )
        self.assertEqual(
            deployment("release-frontend")["spec"]["template"]["spec"]["containers"][0][
                "securityContext"
            ],
            expected | {"runAsUser": 101},
        )

    def test_root_uid_conflicts_with_non_root_default(self):
        self.values["components"]["frontend"]["securityContext"] = {"runAsUser": 0}
        self.assertIn(
            "frontend: runAsUser 0 conflicts with runAsNonRoot",
            self.render(self.values, ok=False),
        )


if __name__ == "__main__":
    unittest.main()
