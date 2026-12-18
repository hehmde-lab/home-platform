"""Exercise the container-only half of the backup protocol without service access."""

import importlib.util
import io
import json
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location(
    "exporter", Path(__file__).resolve().parents[1] / "images/backup/export.py"
)
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


def example_client(data=b"data"):
    client = Mock()
    client.list_buckets.return_value = {"Buckets": [{"Name": "example"}]}
    client.get_paginator.return_value.paginate.return_value = [
        {
            "Contents": [
                {
                    "Key": "../private",
                    "ETag": '"123"',
                    "Size": len(data),
                    "LastModified": datetime(2026, 1, 1, tzinfo=timezone.utc),
                }
            ]
        },
        {},
    ]
    client.get_object.return_value = {"ETag": '"123"', "Body": io.BytesIO(data)}
    client.head_object.return_value = {
        "ETag": '"123"',
        "ContentLength": len(data),
        "ContentType": "image/png",
    }
    return client


def connection():
    return (
        json.dumps(
            dict(protocol=1, postgres="127.0.0.1", password="test-only")
        ).encode()
        + b"\n"
    )


class ExportTests(unittest.TestCase):
    def test_stream_only_captured_objects_and_omit_credentials(self):
        client = example_client()
        name = next(iter(worker.inventory(client)["objects"]))
        self.assertRegex(name, "^[0-9a-f]{64}$")
        request = (
            connection()
            + b"manifest\n"
            + json.dumps([name, 0, 4]).encode()
            + b"\ndone\n"
        )
        out = io.BytesIO()
        with (
            patch.object(worker, "silo", return_value=client),
            patch.object(worker, "databases", return_value=["postgres"]),
            patch.object(worker, "dump") as dump,
        ):
            worker.serve(io.BytesIO(request), out)
        self.assertEqual(dump.call_count, 2)
        self.assertNotIn(b"test-only", out.getvalue())
        meta, point, data = out.getvalue().split(b"\n", 2)
        self.assertEqual(json.loads(meta), {"protocol": 1, "databases": ["postgres"]})
        self.assertEqual(
            json.loads(point)["objects"][name]["headers"]["ContentType"], "image/png"
        )
        self.assertEqual(data, b"data")
        client.get_object.assert_called_once_with(
            Bucket="example", Key="../private", IfMatch='"123"', Range="bytes=0-3"
        )

    def test_reject_changed_or_truncated_content_and_invalid_ranges(self):
        for content, tag in [(b"dat", '"123"'), (b"data", '"456"')]:
            client = example_client()
            client.get_object.return_value = {"ETag": tag, "Body": io.BytesIO(content)}
            item = next(iter(worker.inventory(client)["objects"].values()))
            with self.assertRaises(ValueError):
                worker.read_block(client, item, 0, 4)
            for start, size in ((-1, 1), (1, 4), (0, 0), (0, 2**32)):
                with self.assertRaises(ValueError):
                    worker.read_block(client, item, start, size)
            self.assertEqual(client.get_object.call_count, 1)

    def test_invalid_protocol_does_not_connect(self):
        with patch.object(worker, "silo") as client:
            with self.assertRaises(ValueError):
                worker.serve(io.BytesIO(b'{"protocol":2}\n'), io.BytesIO())
            client.assert_not_called()

    def test_inventory_change_aborts_before_media(self):
        client = example_client()
        client.list_buckets.side_effect = [
            {"Buckets": [{"Name": "example"}]},
            {"Buckets": []},
        ]
        with (
            patch.object(worker, "silo", return_value=client),
            patch.object(worker, "databases", return_value=["postgres"]),
            patch.object(worker, "dump"),
        ):
            with self.assertRaisesRegex(RuntimeError, "Silo changed"):
                worker.serve(io.BytesIO(connection() + b"manifest\n"), io.BytesIO())
        client.get_object.assert_not_called()

    def test_unsafe_database_rejected(self):
        with patch.object(
            subprocess, "check_output", return_value=b'["postgres","host=invalid"]'
        ):
            with self.assertRaises(ValueError):
                worker.databases({})

    def test_failed_dump_or_validation_never_completes_stream(self):
        for bad in (0, 1):
            source = Mock(stdout=io.BytesIO(b"PGDMP"))
            target = Mock(stdin=io.BytesIO())
            source.wait.return_value = int(bad == 0)
            target.wait.return_value = int(bad == 1)
            out = io.BytesIO()
            with patch.object(subprocess, "Popen") as start:
                start.return_value.__enter__.side_effect = [source, target]
                with self.assertRaises(RuntimeError):
                    worker.dump(out, {}, "postgres")
                self.assertNotIn(b"sha256", out.getvalue())
                self.assertEqual(start.call_args_list[1].args[0][0], "pg_restore")
