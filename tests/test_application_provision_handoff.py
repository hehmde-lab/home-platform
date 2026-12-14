"""Verify ownership handoff can skip jobs without omitting infrastructure policy."""
import subprocess
import tempfile
import unittest
import os
import shutil
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[1] / "helm" / "application"
GIT_BASH = Path('C:/Program Files/Git/bin/bash.exe')
BASH = str(GIT_BASH) if GIT_BASH.exists() else shutil.which('bash')
VALUES = """\
infrastructure:
  name: demo
  namespace: demo
  credentialsSecretName: demo-secret
  provisionerServiceAccountName: demo-provisioner
  database: { enabled: true, name: demo, username: demo, collation: utf8mb4_0900_ai_ci, clientPodSelectors: [{ app: backend }] }
  media: { enabled: true, bucket: demo-media, policyName: demo-media, quota: 1GiB, clientPodSelectors: [{ app: backend }, { app: frontend }] }
"""


class HandoffRenderTest(unittest.TestCase):
    @unittest.skipUnless(BASH, 'bash is required for the container shell test')
    def test_silo_alias_accepts_newline_terminated_legacy_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / 'values.yaml'
            values.write_text(VALUES, encoding='utf-8')
            output = subprocess.run(['helm', 'template', 'demo', str(CHART), '--namespace', 'demo',
                                     '-f', str(values)], check=True, capture_output=True, text=True).stdout
        jobs = [item for item in yaml.safe_load_all(output)
                if item and item['kind'] == 'Job' and item['metadata']['name'].startswith('demo-silo-')]
        script = jobs[0]['spec']['template']['spec']['containers'][0]['args'][0].split('mc mb', 1)[0]
        stub = 'mc() { [ "$5" = testuser ] && [ "$6" = testpassword ]; }\n'
        for suffix in ('', '\n'):
            env = dict(os.environ, SILO_ENDPOINT='http://example', MINIO_ROOT_USER='testuser' + suffix,
                       MINIO_ROOT_PASSWORD='testpassword' + suffix)
            subprocess.run([BASH, '-ec', stub + script], env=env, check=True, timeout=5)

    def render(self, disable_jobs=False):
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.yaml"
            values.write_text(VALUES, encoding="utf-8")
            command = ["helm", "template", "demo", str(CHART), "--namespace", "demo", "--values", str(values)]
            if disable_jobs:
                command.extend(["--set", "infrastructure.runProvisionJobs=false"])
            output = subprocess.run(command, check=True, capture_output=True, text=True).stdout
        return {(item["kind"], item["metadata"]["name"]) for item in yaml.safe_load_all(output) if item}

    def test_skip_jobs_preserves_required_infrastructure(self):
        normal = self.render()
        handoff = self.render(disable_jobs=True)
        self.assertEqual(len([item for item in normal if item[0] == "Job"]), 3)
        self.assertFalse(any(item[0] == "Job" for item in handoff))
        self.assertEqual(handoff, {item for item in normal if item[0] != "Job"})
        self.assertTrue({("ServiceAccount", "demo-provisioner"), ("Role", "demo-application-credentials"), ("ConfigMap", "demo-silo-policy")} <= handoff)

    def test_missing_client_selectors_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / 'values.yaml'
            values.write_text(VALUES, encoding='utf-8')
            for service in ('database', 'media'):
                result = subprocess.run(['helm', 'template', 'demo', str(CHART), '--namespace', 'demo',
                                         '-f', str(values), '--set', f'infrastructure.{service}.clientPodSelectors=null'],
                                        capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0, service)
                self.assertIn('clientPodSelectors', result.stderr)


if __name__ == "__main__":
    unittest.main()
