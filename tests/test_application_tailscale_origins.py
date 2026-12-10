"""Verify concurrent ingress preserves the ordered media origin list."""
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[1] / "helm" / "application"
VALUES = """\
configMaps:
  gugum-platform-contract:
    GUGUM_MEDIA_PUBLIC_ENDPOINTS: http://hehmde-pi.local
tailscaleIngress:
  name: gugum-private
  hostname: gugum
  tags: tag:gugum
  serviceName: gugum-frontend
  servicePort: 80
  endpointConfigMap: gugum-platform-contract
  endpointListKey: GUGUM_MEDIA_PUBLIC_ENDPOINTS
"""


class TailscaleOriginsTest(unittest.TestCase):
    def render(self, *options):
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.yaml"
            values.write_text(VALUES, encoding="utf-8")
            cmd = ["helm", "template", "gugum", str(CHART), "-n", "gugum", "-f", str(values), *options]
            result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        return [item for item in yaml.safe_load_all(result.stdout) if item]

    def origins(self, resources):
        return next(item["data"]["GUGUM_MEDIA_PUBLIC_ENDPOINTS"] for item in resources
                    if item["kind"] == "ConfigMap" and item["metadata"]["name"] == "gugum-platform-contract")

    def test_local_origin_only(self):
        self.assertEqual(self.origins(self.render()), "http://hehmde-pi.local")

    def test_tailscale_is_added_once_without_replacing_local(self):
        opts = ["--set", "tailscaleIngress.enabled=true", "--set-string", "tailscaleIngress.fqdn=gugum.example.ts.net"]
        expected = "http://hehmde-pi.local,https://gugum.example.ts.net"
        resources = self.render(*opts)
        self.assertEqual(self.origins(resources), expected)
        self.assertTrue(any(item["kind"] == "Ingress" and item["spec"].get("ingressClassName") == "tailscale" for item in resources))
        self.assertEqual(self.origins(self.render(*opts, "--set-string", "configMaps.gugum-platform-contract.GUGUM_MEDIA_PUBLIC_ENDPOINTS=http://hehmde-pi.local\\,https://gugum.example.ts.net")), expected)


if __name__ == "__main__":
    unittest.main()
