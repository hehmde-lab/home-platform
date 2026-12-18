import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.metrics import host_metrics as metrics


class HostMetricsTest(unittest.TestCase):
    @patch.object(metrics.time, "sleep")
    def test_cpu_and_memory(self, sleep):
        with patch.object(
            Path,
            "read_text",
            side_effect=[
                "cpu 10 0 0 10 0 0 0 0 0 0\ncpu0 10\ncpu1 20",
                "cpu 20 0 0 15 5 0 0 0 9 0\ncpu0 20\ncpu1 30",
                "MemTotal: 8192 kB\nMemFree: 512 kB\nMemAvailable: 2048 kB",
            ],
        ):
            self.assertEqual(metrics.cpu_sample(), (1, 2))
            self.assertEqual(metrics.memory_sample(), (6144 * 1024, 8192 * 1024))
        sleep.assert_called_once_with(1)
        with patch.object(metrics, "cpu_ticks", return_value=(2, 100, 10)):
            self.assertEqual(metrics.cpu_sample(), (None, 2))

    def test_optional_sensor(self):
        with tempfile.TemporaryDirectory() as folder:
            zone = Path(folder)
            with patch.object(Path, "glob", return_value=[zone]):
                self.assertIsNone(metrics.cpu_temperature())
                (zone / "type").write_text("usb")
                (zone / "temp").write_text("41000")
                self.assertIsNone(metrics.cpu_temperature())
                (zone / "type").write_text("cpu-thermal")
                self.assertEqual(metrics.cpu_temperature(), 41)
                (zone / "temp").write_text("invalid")
                self.assertIsNone(metrics.cpu_temperature())

    def test_shared_filesystems_and_reserved_blocks(self):
        stats = SimpleNamespace(f_blocks=10, f_bfree=4, f_bavail=3, f_frsize=4096)
        with (
            patch.object(
                metrics.os,
                "stat",
                side_effect=[
                    SimpleNamespace(st_dev=1),
                    SimpleNamespace(st_dev=1),
                    PermissionError(),
                ],
            ),
            patch.object(metrics.os, "statvfs", return_value=stats, create=True),
        ):
            self.assertEqual(
                metrics.disks(),
                [{"Name": "System", "Used": 24576, "Available": 12288, "Total": 40960}],
            )

    @patch.object(metrics.ssl, "create_default_context")
    @patch.object(metrics.http.client, "HTTPSConnection")
    def test_scoped_publish_and_rejection(self, connect, context):
        connection = connect.return_value
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, CREDENTIALS_DIRECTORY=folder),
        ):
            (Path(folder) / "token").write_text("fixture\n")
            connection.getresponse.return_value.status = 200
            metrics.publish({"CPU": 1})
            context.assert_called_once_with(cafile=Path(folder) / "ca.crt")
            connect.assert_called_once_with(
                "127.0.0.1", 6443, timeout=5, context=context.return_value
            )
            args, kwargs = connection.request.call_args
            self.assertEqual(
                args,
                ("PATCH", "/api/v1/namespaces/platform/configmaps/atlas-host-metrics"),
            )
            self.assertEqual(kwargs["headers"]["Authorization"], "Bearer fixture")
            self.assertEqual(
                json.loads(kwargs["body"]), {"data": {"snapshot.json": '{"CPU": 1}'}}
            )
            connection.getresponse.return_value.status = 403
            with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
                metrics.publish({})
            self.assertEqual(connection.close.call_count, 2)
