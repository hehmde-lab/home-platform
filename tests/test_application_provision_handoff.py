"""Check service-specific provisioning and policy retention during handoff."""

import os
import shutil
import subprocess
import unittest
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[1] / "helm" / "application"
GIT_BASH = Path("C:/Program Files/Git/bin/bash.exe")
BASH = str(GIT_BASH) if GIT_BASH.exists() else shutil.which("bash")
VALUES = """\
infrastructure:
  name: demo
  namespace: demo
  credentialsSecretName: demo-secret
  provisionerServiceAccountName: demo-provisioner
  database: { enabled: true, name: demo, username: demo, clientPodSelectors: [{ app: backend }] }
  media: { enabled: true, bucket: demo-media, policyName: demo-media, quota: 1GiB, clientPodSelectors: [{ app: backend }, { app: frontend }] }
"""


def template(*settings):
    command = ["helm", "template", "demo", str(CHART), "--namespace", "demo", "-f", "-"]
    for setting in settings:
        command.extend(["--set", setting])
    return subprocess.run(command, input=VALUES, text=True, capture_output=True)


def render(*settings):
    result = template(*settings)
    if result.returncode:
        raise AssertionError(result.stderr)
    return {
        (item["kind"], item["metadata"]["name"]): item
        for item in yaml.safe_load_all(result.stdout)
        if item
    }


class HandoffRenderTest(unittest.TestCase):
    @unittest.skipUnless(BASH, "bash is required for the container shell test")
    def test_silo_alias_accepts_newline_terminated_legacy_credentials(self):
        job = render()["Job", "demo-silo-1"]
        container = job["spec"]["template"]["spec"]["containers"][0]
        script = container["args"][0].split("mc mb", 1)[0]
        stub = 'mc() { [ "$5" = testuser ] && [ "$6" = testpassword ]; }\n'
        for suffix in ("", "\n"):
            env = dict(
                os.environ,
                SILO_ENDPOINT="http://example",
                MINIO_ROOT_USER="testuser" + suffix,
                MINIO_ROOT_PASSWORD="testpassword" + suffix,
            )
            subprocess.run([BASH, "-ec", stub + script], env=env, check=True, timeout=5)

    def test_skip_jobs_preserves_required_infrastructure(self):
        normal = render()
        handoff = render("infrastructure.runProvisionJobs=false")
        self.assertEqual(sum(kind == "Job" for kind, _ in normal), 3)
        self.assertEqual(handoff, {k: v for k, v in normal.items() if k[0] != "Job"})
        self.assertIn(("ServiceAccount", "demo-provisioner"), handoff)
        self.assertIn(("Role", "demo-application-credentials"), handoff)
        self.assertIn(("RoleBinding", "demo-application-credentials"), handoff)
        self.assertIn(("ConfigMap", "demo-silo-policy"), handoff)

    def test_single_service_jobs_only_request_their_own_credentials(self):
        for disabled, service, expected, forbidden in (
            ("media", "postgres", "POSTGRES_PASSWORD", "SILO_"),
            ("database", "silo", "SILO_SECRET_KEY", "POSTGRES_"),
        ):
            with self.subTest(service=service):
                resources = render(f"infrastructure.{disabled}.enabled=false")
                jobs = {
                    name: obj["spec"]["template"]["spec"]
                    for (kind, name), obj in resources.items()
                    if kind == "Job"
                }
                self.assertEqual(set(jobs), {"demo-credentials-1", f"demo-{service}-1"})
                create = jobs["demo-credentials-1"]["containers"][0]
                read = jobs[f"demo-{service}-1"]["initContainers"][0]
                for container in (create, read):
                    self.assertIn(expected, container["args"][0])
                    self.assertNotIn(forbidden, container["args"][0])
                self.assertEqual(
                    ("ConfigMap", "demo-silo-policy") in resources, service == "silo"
                )

    def test_tool_images_support_digests_and_platform_pull_secret(self):
        digest = "sha256:" + "a" * 64
        resources = render(
            f"tooling.kubectlImage.tag={digest}",
            f"silo.clientImage.tag={digest}",
            "platform.imagePullSecrets[0].name=tools",
        )
        for (kind, name), resource in resources.items():
            if kind != "Job":
                continue
            pod = resource["spec"]["template"]["spec"]
            self.assertEqual(pod["imagePullSecrets"], [{"name": "tools"}])
            kubectl = (
                pod["containers"]
                if name == "demo-credentials-1"
                else pod["initContainers"]
            )
            self.assertTrue(kubectl[0]["image"].endswith("/kubectl@" + digest))
            if name == "demo-silo-1":
                self.assertTrue(pod["containers"][0]["image"].endswith("/mc@" + digest))

    def test_invalid_input_fails_closed_even_during_handoff(self):
        for key, value in (
            ("database.clientPodSelectors", "null"),
            ("media.clientPodSelectors", "null"),
            ("media.quota", "0GB"),
            ("database.username", "bad-name"),
            ("namespace", "other"),
        ):
            for jobs in ("true", "false"):
                with self.subTest(key=key, jobs=jobs):
                    result = template(
                        f"infrastructure.runProvisionJobs={jobs}",
                        f"infrastructure.{key}={value}",
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(key.split(".")[-1], result.stderr)


if __name__ == "__main__":
    unittest.main()
