"""Check the opt-in K3s operator installation stays isolated and secret-free."""
import subprocess
import unittest
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[1] / "helm" / "home-platform"


def render(*options):
    result = subprocess.run(
        ["helm", "template", "home-platform", str(CHART), "-n", "platform", *options],
        capture_output=True, text=True, check=True,
    )
    return [resource for resource in yaml.safe_load_all(result.stdout) if resource]


class TailscaleOperatorChartTest(unittest.TestCase):
    def test_disabled_by_default(self):
        self.assertFalse(any(r["kind"] == "HelmChart" for r in render()))

    def test_enabled_chart_uses_isolated_namespace_and_no_credential_values(self):
        resources = render("--set", "tailscaleOperator.enabled=true")
        chart = next(r for r in resources if r["kind"] == "HelmChart")
        self.assertEqual(chart["metadata"]["namespace"], "kube-system")
        self.assertEqual(chart["spec"]["targetNamespace"], "tailscale")
        self.assertEqual(chart["spec"]["version"], "1.106.4")
        self.assertEqual(chart["spec"]["failurePolicy"], "abort")
        self.assertNotIn("valuesContent", chart["spec"])
        self.assertNotIn("set", chart["spec"])
        self.assertFalse(any(r["kind"] == "Secret" and r["metadata"]["name"] == "operator-oauth"
                             for r in resources))


if __name__ == "__main__":
    unittest.main()
