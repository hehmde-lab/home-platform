"""Verify the Silo storage boundary for the canonical platform chart."""

import subprocess
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def render(chart, *args):
    output = subprocess.run(
        [
            "helm",
            "template",
            "home-platform",
            str(ROOT / chart),
            "--namespace",
            "platform",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [doc for doc in yaml.safe_load_all(output) if isinstance(doc, dict)]


class SiloStorageTests(unittest.TestCase):
    def test_silo_can_stop_and_restart_with_the_same_claim(self):
        for count in (0, 1):
            with self.subTest(replicas=count):
                docs = render("helm/home-platform", "--set", f"silo.replicas={count}")
                deployment = next(
                    doc
                    for doc in docs
                    if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "silo"
                )
                self.assertEqual(deployment["spec"]["replicas"], count)
                volume = deployment["spec"]["template"]["spec"]["volumes"][0]
                self.assertEqual(
                    volume["persistentVolumeClaim"]["claimName"], "platform-silo-data"
                )

    def test_silo_rejects_multiple_writers_and_invalid_replica_counts(self):
        for count in ("2", "-1", "1.5", "true", "null"):
            with self.subTest(replicas=count):
                with self.assertRaises(subprocess.CalledProcessError) as error:
                    render("helm/home-platform", "--set", f"silo.replicas={count}")
                self.assertIn("silo.replicas must be 0 or 1", error.exception.stderr)

    def test_pi_values_select_retained_silo_volume(self):
        docs = render(
            "helm/home-platform", "-f", str(ROOT / "helm/home-platform/values-pi.yaml")
        )
        pvs = {
            d["metadata"]["name"]: d for d in docs if d["kind"] == "PersistentVolume"
        }
        self.assertEqual(
            pvs["platform-silo-data"]["spec"]["local"]["path"], "/var/lib/platform/silo"
        )
        self.assertEqual(
            pvs["platform-silo-data"]["spec"]["persistentVolumeReclaimPolicy"], "Retain"
        )
        deployment = next(
            d
            for d in docs
            if d["kind"] == "Deployment" and d["metadata"]["name"] == "silo"
        )
        pod = deployment["spec"]["template"]["spec"]
        self.assertEqual(
            pod["volumes"][0]["persistentVolumeClaim"]["claimName"],
            "platform-silo-data",
        )
        self.assertIn(
            "@sha256:03a0c8c46c8d171499b7a7765aaea4e868b1efa6c2706b792f863ceffcf3a293",
            pod["containers"][0]["image"],
        )
        self.assertEqual(deployment["spec"]["strategy"]["type"], "Recreate")
        service = next(
            d
            for d in docs
            if d["kind"] == "Service" and d["metadata"]["name"] == "silo"
        )
        self.assertEqual(service["spec"]["selector"]["app.kubernetes.io/name"], "silo")

    def test_fresh_platform_chart_uses_distinct_silo_volume(self):
        docs = render("helm/home-platform")
        deployment = next(
            d
            for d in docs
            if d["kind"] == "Deployment" and d["metadata"]["name"] == "silo"
        )
        pod = deployment["spec"]["template"]["spec"]
        self.assertEqual(
            pod["volumes"][0]["persistentVolumeClaim"]["claimName"],
            "platform-silo-data",
        )
        self.assertTrue(
            pod["containers"][0]["image"].startswith("docker.io/pgsty/silo@sha256:")
        )


if __name__ == "__main__":
    unittest.main()
