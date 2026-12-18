"""Check the component contract against the publication fixture."""

import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "helm/application"
FIXTURE = ROOT / "tests/fixtures/application-publish-values.yaml"


class ComponentConfigTest(unittest.TestCase):
    def setUp(self):
        self.values = yaml.safe_load(FIXTURE.read_text())

    def render(self, error=None, *, release="demo"):
        result = subprocess.run(
            ["helm", "template", release, str(CHART), "-n", release, "-f", "-"],
            input=yaml.safe_dump(self.values),
            capture_output=True,
            text=True,
        )
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return {
            (obj["kind"], obj["metadata"]["name"]): obj
            for obj in yaml.safe_load_all(result.stdout)
            if obj
        }

    def test_defaults_and_access_are_scoped_to_consumers(self):
        resources = self.render()
        api = resources["Deployment", "demo-api"]["spec"]
        self.assertEqual(api["replicas"], 1)
        self.assertEqual(
            resources["Service", "demo-api"]["spec"]["ports"][0]["port"], 80
        )
        container = api["template"]["spec"]["containers"][0]
        self.assertEqual(container["image"], "ghcr.io/hehmde-lab/demo/api:latest")
        self.assertEqual(container["ports"][0]["containerPort"], 8080)
        self.assertEqual(
            container["readinessProbe"]["httpGet"]["path"], "/actuator/health/readiness"
        )
        self.assertEqual(
            container["securityContext"],
            {
                "runAsNonRoot": True,
                "allowPrivilegeEscalation": False,
                "capabilities": {"drop": ["ALL"]},
                "seccompProfile": {"type": "RuntimeDefault"},
            },
        )
        web = resources["Deployment", "demo-web"]["spec"]["template"]["spec"][
            "containers"
        ][0]
        self.assertEqual(web["livenessProbe"]["httpGet"]["path"], "/")
        self.assertEqual(web["securityContext"], container["securityContext"])
        self.assertNotIn("env", web)
        self.assertNotIn("envFrom", web)
        self.assertNotIn("envFrom", container)
        origin = self.values["gateway"]["origin"]
        expected = {
            "POSTGRES_URL": "postgresql://postgres.platform.svc.cluster.local:5432/demo",
            "SILO_ENDPOINT": "http://silo.platform.svc.cluster.local:9000",
            "SILO_BUCKET": "demo-media",
            "PUBLIC_ORIGIN": origin,
            "LOGOUT_URL": origin + "/outpost.goauthentik.io/sign_out",
            "MEDIA_PUBLIC_PATH_PREFIX": "/signed-media/demo",
            "MEDIA_PUBLIC_ENDPOINTS": origin,
            "LOG_LEVEL": "info",
        }
        self.assertEqual(
            {x["name"]: x["value"] for x in container["env"] if "value" in x}, expected
        )
        refs = {x["name"]: x["valueFrom"] for x in container["env"] if "valueFrom" in x}
        self.assertEqual(
            refs,
            {
                key: {"secretKeyRef": {"name": "demo-platform-secret", "key": key}}
                for key in (
                    "POSTGRES_USERNAME",
                    "POSTGRES_PASSWORD",
                    "SILO_ACCESS_KEY",
                    "SILO_SECRET_KEY",
                )
            },
        )
        for name in ("demo-postgres-access", "demo-silo-access"):
            peers = resources["NetworkPolicy", name]["spec"]["ingress"][0]["from"]
            self.assertEqual(
                [
                    p["podSelector"]["matchLabels"]["app.kubernetes.io/component"]
                    for p in peers
                ],
                ["api"],
            )

    def test_database_name_matches_provisioning_and_connection(self):
        def setting(resource, key):
            pod = resource["spec"]["template"]["spec"]
            env = pod["containers"][0]["env"]
            return next(item["value"] for item in env if item["name"] == key)

        for app, explicit, expected in (
            ("", None, "sample_app"),
            ("image-hub", None, "image_hub"),
            ("image-hub", "archive_v1", "archive_v1"),
        ):
            with self.subTest(app=app, explicit=explicit):
                self.values["nameOverride"] = app
                database = self.values["infrastructure"]["database"]
                database.pop("name", None)
                if explicit:
                    database["name"] = explicit
                resources = self.render(release="sample-app")
                job = resources["Job", f"{app or 'sample-app'}-postgres-1"]
                api = resources["Deployment", "sample-app-api"]

                self.assertEqual(setting(job, "DATABASE"), expected)
                self.assertEqual(
                    setting(api, "POSTGRES_URL"),
                    f"postgresql://postgres.platform.svc.cluster.local:5432/{expected}",
                )

    def test_database_defaults_preserve_validation(self):
        infra = self.values["infrastructure"]
        database = infra["database"]
        database["name"] = "bad-name"
        self.render("invalid database.name")
        database["name"] = ""
        self.render("database.name required")
        del database["name"]
        del database["username"]
        self.render("database.username required")
        database["username"] = "demo"
        infra.update(
            useNameConventions=False,
            name="demo",
            namespace="demo",
            credentialsSecretName="demo-platform-secret",
            provisionerServiceAccountName="demo-provisioner",
        )
        self.render("database.name required")
        infra["useNameConventions"] = True
        self.values["nameOverride"] = "a" * 33
        self.render("invalid database.name")

    def test_separate_data_clients_need_no_gateway(self):
        del self.values["gateway"]
        self.values["components"] = {
            "api": {"config": {"uses": ["database"]}},
            "worker": {"config": {"uses": ["media"]}},
        }
        self.values["infrastructure"].update(
            {"credentialsSecretName": "retained-secret"}
        )
        self.values["infrastructure"]["media"]["bucket"] = "retained-bucket"
        resources = self.render()

        def environment(name):
            container = resources["Deployment", "demo-" + name]["spec"]["template"][
                "spec"
            ]["containers"][0]
            return {x["name"]: x for x in container["env"]}

        self.assertEqual(
            set(environment("api")),
            {"POSTGRES_URL", "POSTGRES_USERNAME", "POSTGRES_PASSWORD"},
        )
        worker = environment("worker")
        self.assertEqual(
            set(worker),
            {"SILO_ENDPOINT", "SILO_BUCKET", "SILO_ACCESS_KEY", "SILO_SECRET_KEY"},
        )
        self.assertEqual(worker["SILO_BUCKET"]["value"], "retained-bucket")
        self.assertEqual(
            worker["SILO_ACCESS_KEY"]["valueFrom"]["secretKeyRef"]["name"],
            "retained-secret",
        )

    def test_invalid_or_conflicting_config_is_rejected(self):
        for config, error in (
            ({"uses": ["other"]}, "unknown config.uses"),
            ({"uses": ["media", "media"]}, "duplicate config.uses"),
            ({"uses": "database"}, "config.uses must be a list"),
            (
                {"uses": ["database"], "env": {"POSTGRES_URL": "invalid"}},
                "duplicate environment variable",
            ),
            ({"env": {"INVALID-NAME": "x"}}, "invalid config.env name"),
            ({"env": {"SETTING": {}}}, "must be a scalar"),
        ):
            with self.subTest(error=error):
                self.values["components"]["web"]["config"] = config
                self.render(error)
        for key in ("BOOTSTRAP_OWNER_SUBJECT", "POSTGRES_PASSWORD", "SILO_SECRET_KEY"):
            with self.subTest(key=key):
                self.values["components"]["web"]["config"] = {"env": {key: "x"}}
                self.render("reserved for config.uses")

    def test_rejects_implicit_or_ambiguous_access(self):
        media = self.values["infrastructure"]["media"]
        media["enabled"] = False
        self.render("infrastructure.media.enabled")
        media["enabled"] = True
        media["clientComponents"] = ["web"]
        self.render("omit clientComponents")
        del media["clientComponents"]
        self.values["componentDefaults"] = {"config": {"uses": ["media"]}}
        self.render("config must be declared per component")

    def test_cron_job_alone_selects_a_scheduled_component(self):
        self.values["components"]["worker"] = {
            "cronJob": {"schedule": "0 3 * * *", "timeZone": "Etc/UTC"}
        }
        resources = self.render()
        self.assertNotIn(("Deployment", "demo-worker"), resources)
        self.assertNotIn(("Service", "demo-worker"), resources)
        spec = resources["CronJob", "demo-worker"]["spec"]["jobTemplate"]["spec"]
        pod = spec["template"]["spec"]
        self.assertEqual(pod["restartPolicy"], "Never")
        self.assertNotIn("env", pod["containers"][0])
        self.assertNotIn("ports", pod["containers"][0])

    def test_scheduled_component_preserves_private_pod_contract(self):
        self.values["registryPullSecret"] = {"enabled": True}
        digest = "sha256:" + "a" * 64
        job = {
            "schedule": "0 3 * * *",
            "timeZone": "Etc/UTC",
            "startingDeadlineSeconds": 900,
            "activeDeadlineSeconds": 3600,
            "backoffLimit": 0,
        }
        self.values["components"]["summary"] = {
            "cronJob": job,
            "config": {
                "uses": ["database", "media"],
                "env": {"LIMIT": 50},
            },
            "image": {"digest": digest},
            "resources": {"limits": {"memory": "512Mi"}},
            "nodeSelector": {"kubernetes.io/arch": "arm64"},
            "podAnnotations": {"example.org/owner": "reports"},
        }
        resources = self.render()
        self.assertNotIn(("Deployment", "demo-summary"), resources)
        self.assertNotIn(("Service", "demo-summary"), resources)
        self.assertIn(("Deployment", "demo-api"), resources)
        self.assertIn(("Service", "demo-api"), resources)
        cron = resources["CronJob", "demo-summary"]
        self.assertEqual(cron["apiVersion"], "batch/v1")
        self.assertEqual(cron["spec"]["concurrencyPolicy"], "Forbid")
        spec = cron["spec"]["jobTemplate"]["spec"]
        for key, expected in job.items():
            source = (
                spec
                if key in ("activeDeadlineSeconds", "backoffLimit")
                else cron["spec"]
            )
            self.assertEqual(source[key], expected)
        template = spec["template"]
        self.assertEqual(template["metadata"]["labels"], cron["metadata"]["labels"])
        self.assertEqual(
            template["metadata"]["annotations"]["example.org/owner"], "reports"
        )
        pod = template["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertEqual(pod["restartPolicy"], "Never")
        self.assertEqual(pod["imagePullSecrets"], [{"name": "ghcr-pull"}])
        self.assertEqual(pod["nodeSelector"]["kubernetes.io/arch"], "arm64")
        worker = pod["containers"][0]
        api = resources["Deployment", "demo-api"]["spec"]["template"]["spec"][
            "containers"
        ][0]
        self.assertEqual(worker["securityContext"], api["securityContext"])
        self.assertEqual(worker["image"], f"ghcr.io/hehmde-lab/demo/summary@{digest}")
        self.assertEqual(worker["resources"]["limits"]["memory"], "512Mi")
        for field in ("ports", "readinessProbe", "livenessProbe", "envFrom"):
            self.assertNotIn(field, worker)
        env = {entry["name"]: entry for entry in worker["env"]}
        self.assertEqual(env.pop("LIMIT")["value"], "50")
        self.assertEqual(
            env,
            {
                entry["name"]: entry
                for entry in api["env"]
                if entry["name"].startswith(("POSTGRES_", "SILO_"))
            },
        )
        for service in ("postgres", "silo"):
            policy = resources["NetworkPolicy", f"demo-{service}-access"]
            peers = policy["spec"]["ingress"][0]["from"]
            self.assertEqual(
                {
                    p["podSelector"]["matchLabels"]["app.kubernetes.io/component"]
                    for p in peers
                },
                {"api", "summary"},
            )

    def test_invalid_scheduled_components_fail_closed(self):
        job = {"schedule": "0 3 * * *", "timeZone": "Etc/UTC"}
        worker = {"cronJob": job}
        for malformed in (None, False, "", [], {}, {"timeZone": "Etc/UTC"}):
            with self.subTest(cronJob=malformed):
                self.values["components"]["worker"] = {"cronJob": malformed}
                self.render("components.worker.cronJob")
        for key, value in (
            ("schedule", "0 0 3 * * *"),
            ("schedule", "@daily"),
            ("timeZone", ""),
            ("concurrencyPolicy", "Never"),
            ("backoffLimit", -1),
            ("activeDeadlineSeconds", 0),
            ("startingDeadlineSeconds", "900"),
            ("suspend", True),
            ("allowManualRun", "true"),
        ):
            with self.subTest(key=key, value=value):
                self.values["components"]["worker"] = {
                    **worker,
                    "cronJob": {**job, key: value},
                }
                self.render(key)
        for override, error in (
            ({"config": {"unknown": True}}, "unknown components.worker.config key"),
            ({"replicas": 1}, "replicas"),
            ({"probes": "spring"}, "probes"),
            ({"service": {}}, "service"),
            ({"podLabels": {"app.kubernetes.io/component": "api"}}, "selectors"),
        ):
            with self.subTest(override=override):
                self.values["components"]["worker"] = {**worker, **override}
                self.render(error)
        self.values["components"]["worker"] = worker
        self.values["gateway"]["routes"][0]["component"] = "worker"
        self.render("cannot target CronJob")
