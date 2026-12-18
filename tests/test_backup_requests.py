"""Exercise the isolated request path without reaching the server or a disk."""

import http.server
import importlib.util
import json
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from copy import deepcopy
from unittest.mock import patch

import yaml
from test_atlas_chart import CHART, VALUES
from test_platform_bootstrap import FakeApi, ROOT

spec = importlib.util.spec_from_file_location(
    "watch", ROOT / "scripts/backup/backup-watch.py"
)
watch = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(pathlib.Path(spec.origin).parent), *sys.path]):
    spec.loader.exec_module(watch)

NAME = "home-platform-backup"
POLICY = "ValidatingAdmissionPolicy"
EXPORTER = "ghcr.io/hehmde-lab/home-platform/backup"
RESOLVED = EXPORTER + "@sha256:" + "a" * 64


class GuardApi(FakeApi):
    guards = {}
    bootstrap = None

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in self.guards:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(self.guards[path]).encode())
        else:
            super().do_GET()


class BackupChart(unittest.TestCase):
    chart = CHART

    def render(self, *settings, valid=True, all_resources=False):
        result = subprocess.run(
            [
                "helm",
                "template",
                "home-platform",
                str(self.chart),
                "-n",
                "platform",
                "-f",
                "-",
                "--set",
                "backup.enabled=true,backup.resolvedImage=" + RESOLVED,
                *settings,
            ],
            input=yaml.safe_dump(VALUES),
            capture_output=True,
            text=True,
        )
        if not valid:
            self.assertNotEqual(result.returncode, 0)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [obj for obj in yaml.safe_load_all(result.stdout) if obj]
        if all_resources:
            return {(obj["kind"], obj["metadata"]["name"]): obj for obj in docs}
        return {obj["kind"]: obj for obj in docs if obj["metadata"]["name"] == NAME}

    def test_schedule_is_opt_in_and_runs_without_host_or_network_access(self):
        self.assertFalse(self.render("--set", "backup.enabled=false"))
        self.assertIn(
            "booleans", self.render("--set-string", "backup.enabled=false", valid=False)
        )
        objects = self.render()
        self.assertNotIn("RoleBinding", objects)
        self.assertEqual(
            objects["Namespace"]["metadata"]["labels"][
                "pod-security.kubernetes.io/enforce"
            ],
            "restricted",
        )
        self.assertEqual(
            objects["NetworkPolicy"]["spec"],
            {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]},
        )
        cron = objects["CronJob"]["spec"]
        self.assertEqual(
            (cron["schedule"], cron["timeZone"], cron["concurrencyPolicy"]),
            ("30 0 * * *", "Etc/UTC", "Forbid"),
        )
        pod = cron["jobTemplate"]["spec"]["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertEqual(pod["nodeSelector"], {"home-platform/storage": "true"})
        self.assertTrue(pod["securityContext"]["runAsNonRoot"])
        self.assertEqual(set(pod["volumes"][0]), {"name", "downwardAPI"})
        self.assertIn(watch.RESULT, str(pod["volumes"]))

    def test_exporter_has_no_credentials_or_standing_workload(self):
        name = NAME + "-export"
        disabled = self.render("--set", "backup.enabled=false", all_resources=True)
        self.assertNotIn(name, str(disabled))
        docs = self.render(all_resources=True)
        self.assertEqual(
            {kind for kind, n in docs if n == name}, {"PodTemplate", "NetworkPolicy"}
        )
        template = docs["PodTemplate", name]
        guard = "platform-protect-backup-export"
        policy = docs[POLICY, guard]["spec"]
        self.assertEqual(policy["failurePolicy"], "Fail")
        self.assertIn("system:masters", policy["validations"][0]["expression"])
        self.assertIn(name, policy["matchConditions"][0]["expression"])
        self.assertIn(
            "podtemplates", policy["matchConstraints"]["resourceRules"][0]["resources"]
        )
        self.assertIn(
            "pods/exec", policy["matchConstraints"]["resourceRules"][1]["resources"]
        )
        self.assertEqual(
            docs[POLICY + "Binding", guard]["spec"],
            {"policyName": guard, "validationActions": ["Deny"]},
        )
        self.assertEqual(template["metadata"]["namespace"], "platform")
        self.assertEqual(
            template["template"]["metadata"]["annotations"],
            {
                "home-platform.hehmde.dev/keep-daily": "14",
                "home-platform.hehmde.dev/keep-weekly": "8",
                "home-platform.hehmde.dev/keep-monthly": "6",
            },
        )
        spec = template["template"]["spec"]
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertFalse(spec["enableServiceLinks"])
        self.assertNotIn("volumes", spec)
        self.assertEqual(spec["imagePullSecrets"], [{"name": "ghcr-pull"}])
        self.assertEqual(spec["activeDeadlineSeconds"], 86400)
        self.assertEqual(spec["restartPolicy"], "Never")
        self.assertEqual(spec["securityContext"]["runAsUser"], 65532)
        self.assertEqual(spec["securityContext"]["runAsGroup"], 65532)
        (container,) = spec["containers"]
        self.assertEqual(container["name"], "export")
        self.assertEqual(container["command"][:2], ["/usr/bin/python3", "-c"])
        self.assertIn("signal.SIGTERM", container["command"][2])
        self.assertEqual(container["image"], RESOLVED)
        self.assertEqual(container["imagePullPolicy"], "IfNotPresent")
        self.assertFalse({"volumeMounts", "env", "envFrom"} & container.keys())
        self.assertEqual(
            container["securityContext"],
            {
                "allowPrivilegeEscalation": False,
                "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]},
            },
        )
        selector = {"matchLabels": {"app.kubernetes.io/name": name}}
        self.assertEqual(
            template["template"]["metadata"]["labels"], selector["matchLabels"]
        )
        policy = docs["NetworkPolicy", name]
        self.assertEqual(policy["metadata"]["namespace"], "platform")
        egress = []
        for svc, port in (("postgres", 5432), ("silo", 9000)):
            target = {"matchLabels": {"app.kubernetes.io/name": svc}}
            ports = [{"protocol": "TCP", "port": port}]
            egress.append({"to": [{"podSelector": target}], "ports": ports})
            ingress = docs["NetworkPolicy", svc + "-clients"]["spec"]
            self.assertEqual(ingress["podSelector"], target)
            self.assertIn({"podSelector": selector}, ingress["ingress"][0]["from"])
            self.assertEqual(ingress["ingress"][0]["ports"], ports)
        self.assertEqual(
            policy["spec"],
            {
                "podSelector": selector,
                "policyTypes": ["Ingress", "Egress"],
                "egress": egress,
            },
        )

    def test_exporter_requires_resolution_and_preserves_explicit_pin(self):
        defaults = yaml.safe_load((CHART / "values.yaml").read_text())["backup"]
        self.assertEqual(defaults["image"], EXPORTER + ":latest")
        self.assertEqual(defaults["resolvedImage"], "")
        self.assertIn(
            "scripts/setup-home-platform.sh",
            self.render("--set", "backup.resolvedImage=", valid=False),
        )
        pin = EXPORTER + "@sha256:" + "b" * 64
        for resolution in ("", RESOLVED):
            with self.subTest(resolution=resolution):
                docs = self.render(
                    "--set",
                    f"backup.image={pin},backup.resolvedImage={resolution}",
                    all_resources=True,
                )
                pod = docs["PodTemplate", NAME + "-export"]["template"]["spec"]
                self.assertEqual(pod["containers"][0]["image"], pin)

    def test_backup_settings_and_invalid_inputs(self):
        docs = self.render(
            "--set",
            "backup.schedule=10 2 * * *,backup.retention.weekly=12",
            all_resources=True,
        )
        self.assertEqual(docs["CronJob", NAME]["spec"]["schedule"], "10 2 * * *")
        attrs = docs["PodTemplate", NAME + "-export"]["template"]["metadata"][
            "annotations"
        ]
        self.assertEqual(attrs["home-platform.hehmde.dev/keep-weekly"], "12")
        for option in (
            "backup.image=ghcr.io/other/backup:latest",
            "backup.image=" + EXPORTER + ":candidate",
            "backup.resolvedImage=" + EXPORTER + ":latest",
            "backup.resolvedImage=" + EXPORTER + "@sha256:abc",
            "backup.resolvedImage=" + RESOLVED.replace("/backup@", "/atlas@"),
            "backup.resolvedImage=true",
            "backup.image=ghcr.io/hehmde-lab/home-platform/atlas@sha256:" + "b" * 64,
            "backup.schedule=TZ=UTC 10 2 * * *",
            "backup.retention.daily=0",
            "backup.retention.monthly=3651",
            "backup.retention.weekly=-1",
            "backup.retention.daily=2.5",
            "silo.enabled=false",
            "postgres.enabled=false",
            "silo.service.s3Port=9010",
            "postgres.name=other",
            "networkPolicy.enabled=false",
            "networkPolicy.defaultDenyIngress=false",
        ):
            with self.subTest(option=option):
                self.render("--set", option, valid=False)

    def test_only_installed_unmodified_guard_enables_atlas(self):
        settings = [
            "--set",
            "atlas.manualRunsEnabled=true,atlas.discoverAllByDefault=true",
        ]
        prepared = self.render(*settings, "--set", "backup.prepareGuard=true")
        self.assertNotIn("RoleBinding", prepared)
        self.assertNotIn(
            "RoleBinding",
            self.render(*settings, "--set", "atlas.namespaces={platform}"),
        )
        self.assertNotIn(
            "RoleBinding", self.render(*settings, "--set", "atlas.routing=disabled")
        )
        self.assertIn("requires the installed", self.render(*settings, valid=False))
        GuardApi.guards = {}
        for kind, endpoint in (
            (POLICY, "validatingadmissionpolicies"),
            (POLICY + "Binding", "validatingadmissionpolicybindings"),
        ):
            doc = prepared[kind]
            doc["metadata"]["labels"] = {"app.kubernetes.io/managed-by": "Helm"}
            doc["metadata"]["annotations"] = {
                "meta.helm.sh/release-name": "home-platform",
                "meta.helm.sh/release-namespace": "platform",
            }
            GuardApi.guards[
                f"/apis/admissionregistration.k8s.io/v1/{endpoint}/{NAME}"
            ] = doc

        class Server(http.server.ThreadingHTTPServer):
            request_queue_size = 64

        with (
            Server(("127.0.0.1", 0), GuardApi) as server,
            tempfile.TemporaryDirectory() as folder,
        ):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                # Only simulate Kubernetes discovery for the backup templates.
                self.chart = pathlib.Path(folder) / "chart"
                (self.chart / "templates").mkdir(parents=True)
                for relative in (
                    "Chart.yaml",
                    "values.yaml",
                    "templates/_helpers.tpl",
                    "templates/_backup-guard.tpl",
                    "templates/backup.yaml",
                ):
                    shutil.copy(CHART / relative, self.chart / relative)
                config = pathlib.Path(folder) / "config"
                config.write_text(f"""apiVersion: v1
kind: Config
clusters:
- name: mock
  cluster: {{server: "http://127.0.0.1:{server.server_port}"}}
contexts:
- name: mock
  context: {{cluster: mock, user: mock}}
current-context: mock
users:
- name: mock
  user: {{}}
""")
                settings += [
                    "--dry-run=server",
                    "--disable-openapi-validation",
                    "--kubeconfig",
                    str(config),
                ]
                enabled = self.render(*settings)
                self.assertEqual(
                    enabled["RoleBinding"]["subjects"],
                    [
                        {
                            "kind": "ServiceAccount",
                            "name": "platform-atlas-runner",
                            "namespace": "platform",
                        }
                    ],
                )
                self.assertEqual(enabled["Role"]["metadata"]["namespace"], NAME)
                self.assertEqual(
                    enabled["Role"]["rules"][1],
                    {
                        "apiGroups": ["batch"],
                        "resources": ["jobs"],
                        "verbs": ["create"],
                    },
                )
                self.assertEqual(
                    enabled["CronJob"]["metadata"]["annotations"][
                        "home-platform.hehmde.dev/manual-run"
                    ],
                    "true",
                )
                binding = prepared[POLICY + "Binding"]["spec"]
                self.assertEqual(binding["matchResources"]["objectSelector"], {})
                self.assertEqual(binding["paramRef"]["parameterNotFoundAction"], "Deny")
                binding["validationActions"] = ["Warn"]
                self.assertIn(
                    "requires the installed", self.render(*settings, valid=False)
                )
            finally:
                server.shutdown()


class DrivePresence(unittest.TestCase):
    def test_heartbeat_runs_even_during_synchronous_dispatch(self):
        with (
            patch.object(watch, "STOP", threading.Event()),
            patch.object(watch.signal, "signal"),
            patch.dict(watch.os.environ),
            patch.object(watch, "kubectl", return_value={"items": [{}]}),
            patch.object(watch.threading, "Thread") as thread,
            patch.object(watch, "dispatch") as dispatch,
        ):

            def check_started(pod):
                watch.STOP.set()
                thread.assert_called_once_with(target=watch.watch_drive, daemon=True)
                thread.return_value.start.assert_called_once()

            dispatch.side_effect = check_started
            watch.main()

    def test_check_only_udev_metadata_and_refresh_on_change_and_heartbeat(self):
        drive = watch.backup_drive
        marker = json.dumps(
            {
                "device": "/dev/disk/by-id/usb-private",
                "uuid": "01234567-89ab-cdef-0123-456789abcdef",
            }
        )
        self.enterContext(patch.object(pathlib.Path, "read_text", return_value=marker))
        self.enterContext(
            patch.object(pathlib.Path, "is_block_device", return_value=True)
        )
        self.enterContext(patch.object(pathlib.Path, "exists", return_value=True))
        match = self.enterContext(
            patch.object(pathlib.Path, "samefile", return_value=True)
        )
        self.enterContext(
            patch.object(drive.time, "monotonic", side_effect=[1, 2, 601, 602])
        )
        run = self.enterContext(patch.object(subprocess, "run"))
        last = drive.report_presence(None)
        drive.report_presence(last)
        self.assertEqual(run.call_count, 1)
        last = drive.report_presence(last)
        match.return_value = False
        drive.report_presence(last)
        self.assertEqual(run.call_count, 3)
        for call, status in zip(
            run.call_args_list, ["Connected", "Connected", "Disconnected"]
        ):
            cmd = call.args[0]
            self.assertEqual(cmd[0], "kubectl")
            self.assertNotIn("private", " ".join(cmd))
            key, value = cmd[-1].split("=", 1)
            self.assertEqual(key, "home-platform.hehmde.dev/backup-drive")
            self.assertEqual(json.loads(value)["Status"], status)
            self.assertRegex(
                json.loads(value)["ObservedAt"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"
            )

    def test_failed_heartbeat_can_retry(self):
        with (
            patch.object(
                pathlib.Path,
                "read_text",
                return_value='{"device":"absent","uuid":"01234567-89ab-cdef-0123-456789abcdef"}',
            ),
            patch.object(pathlib.Path, "is_block_device", return_value=False),
            patch.object(subprocess, "run", side_effect=OSError),
        ):
            self.assertIsNone(watch.backup_drive.report_presence(None))


class Requests(unittest.TestCase):
    def setUp(self):
        template = {"spec": {"containers": [{"name": "request"}]}}
        self.cron = {
            "metadata": {"namespace": NAME, "name": NAME, "uid": "cron"},
            "spec": {"jobTemplate": {"spec": {"template": template}}},
        }
        self.job = {
            "metadata": {
                "namespace": NAME,
                "name": "scheduled",
                "uid": "job",
                "ownerReferences": [
                    {"kind": "CronJob", "name": NAME, "uid": "cron", "controller": True}
                ],
            },
            "spec": {"template": deepcopy(template)},
        }
        self.pod = {
            "metadata": {
                "namespace": NAME,
                "name": "pod",
                "uid": "request",
                "resourceVersion": "7",
                "ownerReferences": [
                    {
                        "kind": "Job",
                        "name": "scheduled",
                        "uid": "job",
                        "controller": True,
                    }
                ],
            },
            "spec": {"nodeName": socket.gethostname()},
            "status": {"phase": "Running"},
        }

    def test_job_outcome_is_propagated_and_claim_has_resource_version(self):
        for code, state in [(0, "complete"), (75, "drive-disconnected"), (1, "failed")]:
            with (
                patch.object(
                    watch, "kubectl", side_effect=[self.job, self.cron, {}, {}]
                ) as kube,
                patch.object(subprocess, "run") as run,
            ):
                run.return_value.returncode = code
                watch.dispatch(self.pod)
                run.assert_called_once_with([watch.VOLUME], check=False)
                claim, result = [
                    json.loads(call.args[-1])["metadata"]
                    for call in kube.call_args_list[-2:]
                ]
                self.assertEqual(claim["resourceVersion"], "7")
                self.assertEqual(claim["annotations"][watch.RESULT], "running")
                self.assertEqual(result["uid"], "request")
                self.assertEqual(result["annotations"][watch.RESULT], state)

    def test_interrupted_request_and_untrusted_job_do_not_run(self):
        with (
            patch.object(
                watch,
                "kubectl",
                side_effect=[self.job, self.cron, {}, self.job, self.cron, {}],
            ),
            patch.object(subprocess, "run") as run,
        ):
            self.pod["metadata"]["annotations"] = {watch.RESULT: "running"}
            watch.dispatch(self.pod)
            self.pod["metadata"].pop("annotations")
            self.job["metadata"]["ownerReferences"][0]["uid"] = "other"
            watch.dispatch(self.pod)
            run.assert_not_called()

    def test_manual_clone_requires_opt_in_matching_uid_and_unmodified_template(self):
        name = "atlas-" + "a" * 32
        meta = self.job["metadata"]
        meta.pop("ownerReferences")
        meta["name"] = name
        self.pod["metadata"]["ownerReferences"][0]["name"] = name
        meta["labels"] = {
            "home-platform.hehmde.dev/manual-source": "cron",
            "home-platform.hehmde.dev/manual-cronjob": NAME,
        }
        self.assertFalse(watch.approved(self.pod, self.job, self.cron))
        self.cron["metadata"]["annotations"] = {
            "home-platform.hehmde.dev/manual-run": "true"
        }
        self.assertTrue(watch.approved(self.pod, self.job, self.cron))
        self.job["spec"]["template"]["spec"]["hostPID"] = True
        self.assertFalse(watch.approved(self.pod, self.job, self.cron))
