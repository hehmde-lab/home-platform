"""Check the chart-to-host contract including the actual rendered PodTemplate."""

from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import MagicMock, patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "bridge", ROOT / "scripts/backup_export.py"
)
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


class TransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        yaml_text = subprocess.check_output(
            [
                "helm",
                "template",
                "home-platform",
                str(ROOT / "helm/home-platform"),
                "-n",
                "platform",
                "--set",
                "backup.enabled=true,backup.retention.daily=23",
            ]
        )
        cls.template = next(
            d for d in yaml.safe_load_all(yaml_text) if d and d["kind"] == "PodTemplate"
        )
        cls.template["metadata"]["annotations"] = {
            "meta.helm.sh/release-name": "home-platform",
            "meta.helm.sh/release-namespace": "platform",
        }

    def setUp(self):
        self.resource = deepcopy(self.template)
        self.api = self.enterContext(
            patch.object(bridge, "kube", return_value=self.resource)
        )

    def test_settings_restrict_the_request_to_known_fields(self):
        pod, policy = bridge.settings()
        self.assertEqual(policy, dict(daily="23", weekly="8", monthly="6"))
        self.assertRegex(
            pod["metadata"]["name"], "^home-platform-backup-export-[a-f0-9]{24}$"
        )
        self.assertNotIn("annotations", pod["metadata"])
        self.assertEqual(
            pod["spec"]["containers"][0]["image"],
            self.template["template"]["spec"]["containers"][0]["image"],
        )
        self.assertNotIn("volumes", pod["spec"])

    def test_reject_untrusted_inputs_before_launch(self):
        for mutation in (
            {"hostNetwork": True},
            {"volumes": [{"name": "unsafe"}]},
            {"automountServiceAccountToken": True},
            {"serviceAccountName": "admin"},
            {"initContainers": [{}]},
            {"ephemeralContainers": [{}]},
        ):
            self.resource["template"]["spec"] = (
                deepcopy(self.template["template"]["spec"]) | mutation
            )
            with self.assertRaises(ValueError):
                bridge.settings()
        for mutation in (
            {"command": ["sh"]},
            {"image": "example:latest"},
            {"env": [{"name": "PYTHONPATH", "value": "/tmp"}]},
            {"securityContext": {"privileged": True}},
            {"args": ["unsafe"]},
        ):
            self.resource["template"] = deepcopy(self.template["template"])
            self.resource["template"]["spec"]["containers"][0].update(mutation)
            with self.assertRaises(ValueError):
                bridge.settings()
        self.resource["template"] = deepcopy(self.template["template"])
        for count in ("0", "-1", "3651", "1 --prune"):
            self.resource["template"]["metadata"]["annotations"][
                "home-platform.hehmde.dev/keep-daily"
            ] = count
            with self.assertRaises(ValueError):
                bridge.settings()
        self.resource["metadata"]["annotations"]["meta.helm.sh/release-name"] = "other"
        with self.assertRaisesRegex(ValueError, "owner"):
            bridge.settings()

    def test_replacement_or_mutation_cannot_receive_credentials(self):
        pod, _ = bridge.settings()
        for label in ("changed uid", "injected sidecar", "wrong pin"):
            actual = deepcopy(pod)
            actual["metadata"]["uid"] = "fixture"
            if label == "changed uid":
                actual["metadata"]["uid"] = "replacement"
            elif label == "wrong pin":
                actual["spec"]["containers"][0]["image"] = bridge.IMAGE
            else:
                actual["spec"]["containers"].append({"name": "sidecar"})
            self.api.side_effect = [
                {"items": []},
                {"metadata": {"uid": "fixture"}},
                actual,
            ]
            with (
                patch.object(bridge, "connection") as credentials,
                patch.object(subprocess, "run") as cleanup,
                patch.object(subprocess, "Popen") as start,
            ):
                with self.assertRaises(ValueError), bridge.worker(pod):
                    self.fail("unsafe Pod")
                start.assert_not_called()
                credentials.assert_not_called()
                self.assertIn("delete", cleanup.call_args.args[0])
                self.assertEqual(
                    json.loads(cleanup.call_args.kwargs["input"])["preconditions"],
                    {"uid": "fixture"},
                )

    def test_lost_create_reply_reaps_only_reserved_pods(self):
        pod, _ = bridge.settings()
        pod["metadata"]["uid"] = "lost"
        other = deepcopy(pod)
        other["metadata"]["name"] = "some-other-pod"
        self.api.side_effect = [
            {"items": []},
            subprocess.TimeoutExpired("create", 180),
            {"items": [other, pod]},
        ]
        with patch.object(subprocess, "run") as cleanup:
            with self.assertRaises(subprocess.TimeoutExpired), bridge.worker(pod):
                self.fail("unconfirmed Pod")
            cleanup.assert_called_once()
            self.assertEqual(
                json.loads(cleanup.call_args.kwargs["input"])["preconditions"],
                {"uid": "lost"},
            )

    def test_no_credentials_in_argv_or_spec_and_cleanup_after_failure(self):
        pod, _ = bridge.settings()
        pod["metadata"]["uid"] = "fixture"
        self.api.side_effect = [{"items": []}, pod, pod]
        with (
            patch.object(
                bridge, "connection", return_value={"password": "private-example"}
            ),
            patch.object(subprocess, "run") as cleanup,
            patch.object(subprocess, "Popen") as start,
        ):
            proc = start.return_value.__enter__.return_value
            proc.stdin = io.BytesIO()
            proc.poll.return_value = None
            with self.assertRaisesRegex(RuntimeError, "failed"), bridge.worker(pod):
                self.assertEqual(
                    json.loads(proc.stdin.getvalue())["password"], "private-example"
                )
                raise RuntimeError("failed")
            self.assertNotIn("private-example", repr(start.call_args))
            self.assertNotIn("private-example", repr(self.api.call_args_list))
            proc.kill.assert_called_once()
            self.assertIn("delete", cleanup.call_args.args[0])

    def test_explicit_finish_handshake_and_nonzero_exit(self):
        pod, _ = bridge.settings()
        pod["metadata"]["uid"] = "fixture"
        self.api.side_effect = [{"items": []}, pod, pod]
        with (
            patch.object(bridge, "connection", return_value={"protocol": 1}),
            patch.object(subprocess, "run") as cleanup,
            patch.object(subprocess, "Popen") as start,
        ):
            proc = start.return_value.__enter__.return_value
            proc.stdin = MagicMock()
            proc.wait.return_value = 1
            with (
                self.assertRaisesRegex(RuntimeError, "exporter exited"),
                bridge.worker(pod),
            ):
                pass
            proc.stdin.write.assert_called_with(b"done\n")
            cleanup.assert_called_once()
