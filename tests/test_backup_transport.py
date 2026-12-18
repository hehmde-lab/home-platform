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
EXPORTER = "ghcr.io/hehmde-lab/home-platform/backup"
RESOLVED = EXPORTER + "@sha256:" + "a" * 64
spec = importlib.util.spec_from_file_location(
    "bridge", ROOT / "scripts/backup/backup_export.py"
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
                "backup.enabled=true,backup.retention.daily=23,backup.resolvedImage="
                + RESOLVED,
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
        self.lookup = self.enterContext(
            patch.object(bridge, "lookup", return_value=None)
        )
        self.enterContext(patch.object(bridge.time, "sleep"))

    def test_supports_only_the_rendered_idle_command_and_previous_chart(self):
        container = self.resource["template"]["spec"]["containers"][0]
        self.assertEqual(container["command"], bridge.IDLE_COMMAND)
        for command in (bridge.IDLE_COMMAND, ["sleep", "infinity"]):
            container["command"] = command
            pod, _ = bridge.settings()
            self.assertEqual(pod["spec"]["containers"][0]["command"], command)
        container["command"] = bridge.IDLE_COMMAND[:-1] + ["import os"]
        with self.assertRaises(ValueError):
            bridge.settings()

    def test_cleanup_completes_only_a_confirmed_terminal_deletion(self):
        pod, _ = bridge.settings()
        name = pod["metadata"]["name"]
        pod["metadata"]["uid"] = "fixture"
        pod["status"] = {"phase": "Succeeded"}
        deleting = deepcopy(pod)
        deleting["metadata"]["deletionTimestamp"] = "now"
        running = deleting | {"status": {"phase": "Running"}}
        for phase in ("Succeeded", "Failed"):
            deleting["status"]["phase"] = phase
            self.lookup.side_effect = [pod, running, deleting, deleting, None]
            with patch.object(subprocess, "run") as cleanup:
                bridge.remove(name, "fixture")
                first, last = [
                    json.loads(c.kwargs["input"]) for c in cleanup.call_args_list
                ]
                self.assertNotIn("gracePeriodSeconds", first)
                self.assertEqual(first["preconditions"], {"uid": "fixture"})
                self.assertEqual(last, first | {"gracePeriodSeconds": 0})

    def test_reap_confirms_terminal_pod_and_never_forces_running_or_replacement(self):
        pod, _ = bridge.settings()
        pod["metadata"].update(uid="fixture", deletionTimestamp="now")
        self.api.return_value = {"items": [pod]}
        self.lookup.return_value = pod | {"status": {"phase": "Running"}}
        with patch.object(subprocess, "run") as cleanup:
            with patch.object(bridge.time, "monotonic", side_effect=[0, 1, 61]):
                with self.assertRaisesRegex(TimeoutError, "deletion"):
                    bridge.reap()
            replacement = deepcopy(pod)
            replacement["metadata"]["uid"] = "other"
            replacement["status"] = {"phase": "Failed"}
            self.lookup.return_value = replacement
            bridge.reap()
            cleanup.assert_not_called()
            self.lookup.side_effect = [pod | {"status": {"phase": "Failed"}}, None]
            bridge.reap()
            cleanup.assert_called_once()
            self.assertEqual(
                json.loads(cleanup.call_args.kwargs["input"])["gracePeriodSeconds"], 0
            )

    def test_cleanup_tolerates_only_a_confirmed_concurrent_delete(self):
        pod, _ = bridge.settings()
        name = pod["metadata"]["name"]
        pod["metadata"]["uid"] = "fixture"
        with patch.object(
            subprocess, "run", side_effect=subprocess.CalledProcessError(1, "delete")
        ):
            self.lookup.return_value = pod
            with self.assertRaises(subprocess.CalledProcessError):
                bridge.remove(name, "fixture")
            self.lookup.return_value = None
            bridge.remove(name, "fixture")

    def test_settings_restrict_the_request_to_known_fields(self):
        pod, policy = bridge.settings()
        self.assertEqual(policy, dict(daily="23", weekly="8", monthly="6"))
        self.assertRegex(
            pod["metadata"]["name"], "^home-platform-backup-export-[a-f0-9]{24}$"
        )
        self.assertNotIn("annotations", pod["metadata"])
        self.assertEqual(pod["spec"]["containers"][0]["image"], RESOLVED)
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
            {"image": EXPORTER + ":latest"},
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
        for label in ("changed uid", "injected sidecar", "wrong pin", "legacy command"):
            actual = deepcopy(pod)
            actual["metadata"]["uid"] = "fixture"
            if label == "changed uid":
                actual["metadata"]["uid"] = "replacement"
            elif label == "wrong pin":
                actual["spec"]["containers"][0]["image"] = bridge.IMAGE
            elif label == "legacy command":
                actual["spec"]["containers"][0]["command"] = ["sleep", "infinity"]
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
