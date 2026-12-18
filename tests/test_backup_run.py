"""Exercise the encrypted repository without any real cluster or block device."""

import hashlib
import importlib.util
import io
import json
import os
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location(
    "backup_run", Path(__file__).resolve().parents[1] / "scripts/backup-run.py"
)
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)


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


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_conditional_reads_and_untrusted_key_never_used_as_path(self):
        client = example_client()
        objects = engine.inventory(client)["objects"]
        name = next(iter(objects))
        self.assertRegex(name, "^[0-9a-f]{64}$")
        view = engine.ObjectView(client, objects)
        self.assertEqual(view.getattr("/" + name)["st_size"], 4)
        self.assertEqual(view.read("/" + name, 2, 0, 0), b"da")
        self.assertEqual(view.read("/" + name, 256, 2, 0), b"ta")
        self.assertEqual(view.read("/" + name, 1, 4, 0), b"")
        client.get_object.assert_called_once_with(
            Bucket="example", Key="../private", IfMatch='"123"', Range="bytes=0-3"
        )
        with self.assertRaises(FileNotFoundError):
            view.getattr("/../private")

    def test_truncated_or_replaced_media_fails(self):
        for content, tag in [(b"dat", '"123"'), (b"data", '"456"')]:
            client = example_client()
            client.get_object.return_value = {"ETag": tag, "Body": io.BytesIO(content)}
            objects = engine.inventory(client)["objects"]
            with self.assertRaises(OSError):
                engine.ObjectView(client, objects).read(
                    "/" + next(iter(objects)), 4, 0, 0
                )

    def test_sqlite_wal_recovered(self):
        db = self.root / "source.db"
        with closing(sqlite3.connect(db)) as source:
            source.execute("PRAGMA journal_mode=WAL")
            source.execute("CREATE TABLE example(id)")
            source.execute("INSERT INTO example VALUES(23)")
            source.commit()
            engine.sqlite_copy(db, self.root / "copy.db")
        with closing(sqlite3.connect(self.root / "copy.db")) as restored:
            self.assertEqual(
                restored.execute("SELECT id FROM example").fetchone(), (23,)
            )

    def test_database_dumps_binary_and_validate(self):
        data = b"PGDMP\x00\xff\r\n"

        def fake(*args, **kwargs):
            if "psql" in args:
                return b'["postgres","example"]'
            if "pg_restore" in args:
                self.assertEqual(kwargs["stdin"].read(), data)
            else:
                kwargs["stdout"].write(data)

        with patch.object(engine, "run", side_effect=fake) as cmd:
            engine.export_databases(self.root / "postgres")
            self.assertEqual((self.root / "postgres/example.dump").read_bytes(), data)
            self.assertEqual(
                sum("pg_restore" in call.args for call in cmd.call_args_list), 2
            )
            self.assertTrue(
                any("--globals-only" in call.args for call in cmd.call_args_list)
            )

    def test_reject_unsafe_or_connection_string_database(self):
        with patch.object(engine, "run", return_value=b'["postgres","host=invalid"]'):
            with self.assertRaises(ValueError):
                engine.export_databases(self.root / "postgres")

    def test_changing_inventory_aborts_before_archive(self):
        client = example_client()
        client.list_buckets.side_effect = [
            {"Buckets": [{"Name": "example"}]},
            {"Buckets": []},
        ]
        with (
            patch.object(engine, "silo", return_value=client),
            patch.object(engine, "export_databases", return_value=["postgres"]),
            patch.object(engine, "export_platform"),
            patch.object(engine, "archive") as backup,
        ):
            with self.assertRaisesRegex(ValueError, "Silo changed"):
                engine.capture(self.root)
            backup.assert_not_called()

    def test_stable_but_missing_sources_require_review(self):
        prior = {
            "buckets": ["a", "b"],
            "databases": ["postgres", "example"],
            "objects": {"one": {"bucket": "a"}, "two": {"bucket": "b"}},
        }
        for changes in (
            {"buckets": ["a"]},
            {"databases": ["postgres"]},
            {"objects": {}},
            {"objects": {"one": {"bucket": "a"}}},
        ):
            with patch.object(
                engine,
                "run",
                side_effect=[
                    json.dumps(
                        [
                            {
                                "time": "2026-01-01T12:00:00Z",
                                "id": "abc",
                                "tags": [engine.COMPLETE],
                            }
                        ]
                    ),
                    json.dumps(prior),
                ],
            ):
                with self.assertRaisesRegex(ValueError, "inventory loss"):
                    engine.validate_sources(prior | changes)

    def test_partial_cannot_be_tagged(self):
        with patch.object(
            engine,
            "run",
            side_effect=[json.dumps({"snapshot_id": "a" * 64}).encode(), b""],
        ) as cmd:
            with self.assertRaisesRegex(ValueError, "incomplete"):
                engine.archive(self.root, {"file": {"size": 2}})
            self.assertFalse(any("tag" in call.args for call in cmd.call_args_list))

    def test_rotating_checks_precede_retention(self):
        with patch.object(engine, "run") as cmd:
            for day in (10, 10, 16, 18, 27, 35, 55):
                engine.maintain(self.root, day)
            calls = cmd.call_args_list
            self.assertEqual(
                [c.args[2] for c in calls[::2]],
                [f"--read-data-subset={n}/4" for n in (1, 2, 3, 4, 1)],
            )
            self.assertIn(engine.COMPLETE, calls[1].args)
            self.assertIn("--prune", calls[1].args)
            cmd.reset_mock()
            cmd.side_effect = RuntimeError()
            with self.assertRaises(RuntimeError):
                engine.maintain(self.root, 65)
            cmd.assert_called_once()

    def test_missing_mount_never_writes(self):
        with (
            patch.object(engine, "VOLUME", self.root),
            patch.object(engine, "run") as cmd,
            self.assertRaises(ValueError),
        ):
            engine.main()
        cmd.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    @unittest.skipUnless(
        shutil.which("restic"), "requires Debian restic for restore drill"
    )
    def test_real_encrypted_deduplicated_compressed_restore(self):
        password = self.root / "password"
        password.write_text("disposable-example-only\n")
        repo = self.root / "repo"
        data = b"compressible private payload" * 40000
        with patch.dict(
            os.environ,
            {
                "RESTIC_REPOSITORY": str(repo),
                "RESTIC_PASSWORD_FILE": str(password),
                "RESTIC_CACHE_DIR": str(self.root / "cache"),
            },
        ):
            engine.run("restic", "init", "--repository-version", "2")
            client = example_client(data)

            @contextmanager
            def fixture_mount(path, objects):
                path.mkdir()
                for name in objects:
                    file = path / name
                    file.write_bytes(data)
                    os.utime(file, (1000000, 1000000))
                yield

            with (
                patch.object(engine, "silo", return_value=client),
                patch.object(engine, "object_mount", fixture_mount),
                patch.object(engine, "export_databases", return_value=["postgres"]),
                patch.object(engine, "export_platform"),
            ):
                for name in ("first", "next"):
                    (self.root / name).mkdir()
                    engine.capture(self.root / name)
            points = json.loads(
                engine.run("restic", "snapshots", "--json", "--tag", engine.COMPLETE)
            )
            self.assertEqual(len(points), 2)
            first, second = sorted(points, key=lambda p: p["time"])
            self.assertLess(first["summary"]["data_added_packed"], len(data) // 2)
            self.assertGreaterEqual(second["summary"]["files_unmodified"], 1)
            self.assertEqual(second["parent"], first["id"])
            restore = self.root / "restore"
            engine.run("restic", "restore", second["id"], "--target", restore)
            export = restore / "export"
            manifest = json.loads((export / "manifest.json").read_text())
            name, item = next(iter(manifest["objects"].items()))
            self.assertEqual(item["headers"]["ContentType"], "image/png")
            self.assertEqual((restore / "objects" / name).read_bytes(), data)
            for line in (export / "SHA256SUMS").read_text().splitlines():
                digest, file = line.split("  ")
                self.assertEqual(
                    hashlib.sha256((export / file).read_bytes()).hexdigest(), digest
                )
            engine.maintain(self.root, 10)
            password.write_text("wrong\n")
            with self.assertRaises(subprocess.CalledProcessError):
                engine.run("restic", "snapshots")
