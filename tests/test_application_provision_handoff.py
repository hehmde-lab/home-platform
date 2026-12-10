"""Verify ownership handoff can skip jobs without omitting infrastructure policy."""
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[1] / "helm" / "application"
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
