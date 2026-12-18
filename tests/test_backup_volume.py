"""Host backup safeguards. All block and service operations use fakes."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, call, mock_open, patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "volume", ROOT / "scripts/backup/backup-volume.py"
)
host = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", [str(Path(SPEC.origin).parent), *sys.path]):
    SPEC.loader.exec_module(host)
DEVICE = Path("/dev/disk/by-id/usb-test")
CONFIRM = "usb-test:1000000000"


class BackupVolume(unittest.TestCase):
    def setUp(self):
        self.run = self.enterContext(patch.object(host, "run"))
        self.output = self.enterContext(patch.object(host, "output"))
        self.child = self.enterContext(patch.object(subprocess, "run"))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = self.tmp / "backup"
        self.enterContext(
            patch.multiple(
                host,
                CONFIG=config,
                MARKER=config / "drive.json",
                KEY=config / "luks-key",
                PASSWORD=config / "restic-password",
                MOUNT=self.tmp / "mount",
                MAPPER=self.tmp / "mapper",
            )
        )

    def test_requires_idle_whole_usb_drive_and_exact_erase_confirmation(self):
        self.enterContext(patch.object(Path, "is_symlink", return_value=True))
        partition = {
            "type": "part",
            "mountpoints": [None],
            "ro": False,
            "fstype": "ntfs",
        }
        disk = dict(
            partition,
            type="disk",
            tran="usb",
            size=1000000000,
            fstype=None,
            children=[partition, partition],
        )
        self.output.return_value = json.dumps({"blockdevices": [disk]})
        self.assertEqual(host.check_target(DEVICE, CONFIRM), disk["size"])
        for changes in (
            {"type": "part"},
            {"tran": "sata"},
            {"ro": True},
            {"size": 2000000000},
            {"fstype": "crypto_LUKS"},
            {"children": [dict(partition, mountpoints=["/"])]},
            {"children": [dict(partition, mountpoints=["[SWAP]"])]},
            {"children": [dict(partition, children=[{"type": "lvm"}])]},
        ):
            with self.subTest(changes=changes):
                self.output.return_value = json.dumps(
                    {"blockdevices": [disk | changes]}
                )
                with self.assertRaises(ValueError):
                    host.check_target(DEVICE, CONFIRM)
        with self.assertRaises(ValueError):
            host.check_target(Path("/dev/sdb"), CONFIRM)
        self.assertTrue(
            all(c == call("udevadm", "settle") for c in self.run.mock_calls)
        )

    def test_enrollment_is_one_time_and_generates_two_independent_keys(self):
        self.enterContext(patch.object(host, "check_target", return_value=1000000000))
        mounted = self.enterContext(
            patch.object(host, "volume", return_value=nullcontext())
        )
        self.output.side_effect = ["uuid", json.dumps({"version": 2, "id": "a" * 64})]
        host.enroll(DEVICE, CONFIRM)
        mounted.assert_called_once_with(DEVICE, initialize=True)
        self.run.assert_any_call("restic", "init", "--repository-version", "2")
        self.assertEqual(json.loads(host.MARKER.read_text())["uuid"], "uuid")
        self.assertEqual(json.loads(host.MARKER.read_text())["repository"], "a" * 64)
        self.assertNotEqual(host.KEY.read_bytes(), host.PASSWORD.read_bytes())
        self.run.reset_mock()
        with self.assertRaises(FileExistsError):
            host.enroll(DEVICE, CONFIRM)
        self.run.assert_not_called()

    def test_worker_failure_unmounts_and_locks_the_volume(self):
        self.enterContext(patch.object(Path, "is_mount", return_value=True))
        self.enterContext(
            patch.object(Path, "stat", return_value=Mock(st_dev=1, st_rdev=1))
        )
        self.enterContext(patch.object(Path, "chmod"))
        with self.assertRaises(RuntimeError):
            with host.volume(DEVICE):
                raise RuntimeError("failed")
        self.assertEqual(
            self.run.call_args_list[-2:],
            [call("umount", host.MOUNT), call("cryptsetup", "close", host.MAPPER.name)],
        )

    def test_do_not_write_to_underlying_host_filesystem(self):
        host.MOUNT.mkdir()
        with self.assertRaisesRegex(ValueError, "not mounted"):
            with host.volume(DEVICE):
                self.fail("No matching mount")
        self.run.assert_called_with("cryptsetup", "close", host.MAPPER.name)

    def test_unplugged_mismatch_and_attach(self):
        locking = Mock(LOCK_EX=1, LOCK_NB=2)
        self.enterContext(patch.dict(sys.modules, fcntl=locking))
        opened = self.enterContext(patch("builtins.open", mock_open()))
        self.enterContext(patch.dict(os.environ))
        previous = os.umask(0o077)
        self.addCleanup(os.umask, previous)
        device = self.tmp / "device"
        self.enterContext(
            patch.object(host, "configuration", return_value=(device, "uuid", "a" * 64))
        )
        self.assertEqual(host.main([]), 75)
        device.touch()
        self.output.return_value = "wrong"
        for args in ([], ["attach"]):
            with self.assertRaises(ValueError):
                host.main(args)
        self.run.assert_not_called()
        self.child.assert_not_called()
        self.output.return_value = "uuid"
        self.child.return_value.returncode = 0
        opened.reset_mock()

        def during_dispatch(*args, **kwargs):
            # Watcher can acquire the lock before the API finishes responding.
            self.assertTrue(locking.flock.call_args.args[0].__exit__.called)
            return self.child.return_value

        self.child.side_effect = during_dispatch
        host.main(["attach"])
        command = self.child.call_args.args[0]
        self.assertIn("--from=cronjob/home-platform-backup", command)
        self.assertIn("home-platform-backup", command)
        self.assertNotIn(str(device), command)
        self.run.assert_not_called()
        locking.flock.side_effect = BlockingIOError
        self.child.reset_mock()
        self.output.reset_mock()
        with patch("builtins.print") as log:
            self.assertEqual(host.main(["attach"]), 0)
            self.assertIn("busy", log.call_args.args[0])
        for args in ([], ["install"]):
            with self.assertRaises(BlockingIOError):
                host.main(args)
        locking.flock.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            host.main(["attach"])
        self.child.assert_not_called()
        self.output.assert_not_called()
        self.run.assert_not_called()

    def test_install_while_absent_handles_delayed_media_and_repeated_change(self):
        self.enterContext(
            patch.object(
                host, "configuration", return_value=(DEVICE, "test-id", "repo")
            )
        )
        self.enterContext(patch.object(host, "LIBEXEC", self.tmp / "libexec"))
        self.enterContext(patch.object(Path, "chmod"))
        writes = self.enterContext(patch.object(Path, "write_text", autospec=True))
        host.install([])
        files = {item.args[0].name: item.args[1] for item in writes.call_args_list}
        self.assertEqual(
            {
                item.args[0].name
                for item in writes.call_args_list
                if item.args[0].parent == host.LIBEXEC
            },
            {
                "backup-volume",
                "backup-run",
                "backup-watch",
                "backup_export.py",
                "backup_drive.py",
            },
        )
        rule = files["99-home-platform-backup.rules"]
        for part in (
            'ACTION=="add|change"',
            'ENV{ID_FS_UUID}=="test-id"',
            'SYMLINK+="homeplatformbackup"',
            "systemctl --no-block start home-platform-backup-attach.service",
        ):
            self.assertIn(part, rule)
        service = files["home-platform-backup-attach.service"]
        self.assertIn("BindsTo=dev-homeplatformbackup.device", service)
        self.assertIn("RemainAfterExit=yes", service)
        self.run.assert_called_with(
            "systemctl", "restart", "home-platform-backup-watch.service"
        )
        self.output.assert_not_called()

    def test_repository_identity_and_capacity(self):
        self.enterContext(patch.object(host, "REPOSITORY", self.tmp))
        (self.tmp / "config").touch()
        self.output.return_value = json.dumps({"version": 2, "id": "a" * 64})
        fs = Mock(f_bavail=20, f_blocks=100)
        self.enterContext(patch.object(os, "statvfs", return_value=fs, create=True))
        with self.assertRaisesRegex(ValueError, "Repository ID"):
            host.check_repository("b" * 64)
        with patch("builtins.print") as log:
            host.check_repository("a" * 64)
            log.assert_called_once()
        fs.f_bavail = 10
        with self.assertRaisesRegex(RuntimeError, "90%"):
            host.check_repository("a" * 64)

    def test_backup_reports_capacity_and_temperature_only_on_verified_mount(self):
        self.enterContext(patch.object(host, "check_mountpoint"))
        self.enterContext(patch.object(host, "volume", return_value=nullcontext()))
        self.enterContext(patch.object(host, "check_repository"))
        mounted = self.enterContext(patch.object(Path, "is_mount", return_value=False))
        self.enterContext(
            patch.object(
                host.backup_drive, "timestamp", return_value="2026-12-18T19:22:37Z"
            )
        )
        fs = Mock(f_bavail=10, f_bfree=12, f_blocks=100, f_frsize=4096)
        self.enterContext(patch.object(os, "statvfs", return_value=fs, create=True))
        self.child.return_value.returncode = 0
        self.child.return_value.stdout = (
            b'{"temperature":{"current":22},"serial_number":"private"}'
        )
        host.backup(DEVICE, "repo")
        self.assertEqual(self.child.call_count, 1)
        mounted.return_value = True
        host.backup(DEVICE, "repo")
        smart, annotation = [c.args[0] for c in self.child.call_args_list[-2:]]
        self.assertIn("standby", smart)
        self.assertIn("-n", smart)
        self.assertEqual(
            annotation[0:8],
            [
                "kubectl",
                "-n",
                "home-platform-backup",
                "--request-timeout=5s",
                "annotate",
                "networkpolicy",
                "home-platform-backup",
                "--overwrite",
            ],
        )
        readings = {
            k: json.loads(v) for k, v in (s.split("=", 1) for s in annotation[8:])
        }
        self.assertEqual(
            readings,
            {
                "home-platform.hehmde.dev/backup-capacity": {
                    "UsedBytes": 88 * 4096,
                    "AvailableBytes": 10 * 4096,
                    "CapacityAt": "2026-12-18T19:22:37Z",
                },
                "home-platform.hehmde.dev/backup-temperature": {
                    "TemperatureC": 22,
                    "TemperatureAt": "2026-12-18T19:22:37Z",
                },
            },
        )

    def test_missing_smart_and_failed_reporting_do_not_override_backup_failure(self):
        self.enterContext(patch.object(host, "check_mountpoint"))
        self.enterContext(patch.object(host, "volume", return_value=nullcontext()))
        self.enterContext(
            patch.object(host, "check_repository", side_effect=RuntimeError("90% full"))
        )
        self.enterContext(patch.object(Path, "is_mount", return_value=True))
        fs = Mock(f_bavail=3, f_bfree=3, f_blocks=100, f_frsize=4096)
        self.enterContext(patch.object(os, "statvfs", return_value=fs, create=True))
        self.child.side_effect = [
            Mock(stdout=b'{"temperature":{"current":"private"}}'),
            subprocess.TimeoutExpired("annotate", 10),
        ]
        with self.assertRaisesRegex(RuntimeError, "90% full"):
            host.backup(DEVICE, "repo")
        command = self.child.call_args.args[0]
        self.assertIn("backup-capacity", command[-1])
        self.assertNotIn("backup-temperature", " ".join(command))

    def test_attach_retry_reuses_job_name_and_stops_on_denial(self):
        self.enterContext(patch.object(host.time, "sleep"))
        self.child.side_effect = [
            Mock(returncode=1, stderr="timeout"),
            Mock(returncode=1, stderr="Forbidden"),
        ]
        with self.assertRaises(RuntimeError):
            host.attach()
        self.assertEqual(self.child.call_count, 2)
        self.assertEqual(*self.child.call_args_list)


if __name__ == "__main__":
    unittest.main()
