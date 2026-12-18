"""Exercise the encrypted repository without any real cluster or block device."""

import hashlib
import importlib.util
import io
import json
import os
from contextlib import closing, contextmanager
import sys
from test_backup_export import worker, example_client, connection
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location(
    "backup_run", Path(__file__).resolve().parents[1] / "scripts/backup/backup-run.py"
)
engine = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(Path(spec.origin).parent), *sys.path]):
    spec.loader.exec_module(engine)
bridge = engine.backup_export
RETENTION = {"daily": "11", "weekly": "9", "monthly": "7"}


def fixture_stream(data=b"data"):
    # Run the real exporter protocol using fixture services and opaque object keys.
    client = example_client(data)
    name = next(iter(worker.inventory(client)["objects"]))
    request = (
        connection()
        + b"manifest\n"
        + json.dumps([name, 0, len(data)]).encode()
        + b"\ndone\n"
    )
    response = io.BytesIO()

    def dump(out, env, name=None):
        payload = b"PGDMP\x00\xff\r\n" if name else b"roles"
        worker.send(out, {"bytes": len(payload)})
        out.write(payload)
        worker.send(out, {"sha256": hashlib.sha256(payload).hexdigest()})

    with (
        patch.object(worker, "silo", return_value=client),
        patch.object(worker, "databases", return_value=["postgres"]),
        patch.object(worker, "dump", side_effect=dump),
    ):
        worker.serve(io.BytesIO(request), response)
    response.seek(0)
    return bridge.Stream(io.BytesIO(), response)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        if not hasattr(bridge.signal, "SIGALRM"):
            self.enterContext(patch.object(bridge, "signal"))

    def test_exporter_stream_roundtrip(self):
        client = fixture_stream()
        db = client.databases(self.root / "postgres")
        self.assertEqual(
            (self.root / "postgres/postgres.dump").read_bytes(), b"PGDMP\x00\xff\r\n"
        )
        self.assertEqual((self.root / "postgres/globals.sql").read_bytes(), b"roles")
        objects = client.manifest(db)["objects"]
        name = next(iter(objects))
        view = engine.ObjectView(client, objects)
        self.assertEqual(view.getattr("/" + name)["st_size"], 4)
        self.assertEqual(view.read("/" + name, 2, 0, 0), b"da")
        self.assertEqual(view.read("/" + name, 256, 2, 0), b"ta")
        self.assertEqual(view.read("/" + name, 1, 4, 0), b"")
        self.assertEqual(client.writer.getvalue().count(name.encode()), 1)
        with self.assertRaises(FileNotFoundError):
            view.getattr("/../private")

    def test_reject_invalid_database_or_incomplete_stream(self):
        bad = io.BytesIO(b'{"protocol":1,"databases":["postgres","../file"]}\n')
        with self.assertRaises(ValueError):
            bridge.Stream(io.BytesIO(), bad).databases(self.root / "postgres")
        self.assertFalse((self.root / "postgres").exists())
        for index, data in enumerate(
            [
                b'{"bytes":4}\nabc',
                b'{"bytes":1}\nx{"sha256":"wrong"}\n',
                b'{"bytes":-1}\n',
            ]
        ):
            with self.assertRaises(ValueError):
                bridge.Stream(io.BytesIO(), io.BytesIO(data)).dump(
                    self.root / str(index)
                )

    def test_unsafe_object_name_rejected(self):
        invalid = {
            "objects": {
                "../file": {
                    "key": "a",
                    "bucket": "b",
                    "etag": "x",
                    "size": 0,
                    "modified": "now",
                }
            },
            "databases": ["postgres"],
        }
        stream = bridge.Stream(
            io.BytesIO(), io.BytesIO(json.dumps(invalid).encode() + b"\n")
        )
        with self.assertRaises(ValueError):
            stream.manifest(["postgres"])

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

    def test_bad_manifest_never_archived(self):
        stream = Mock()
        stream.manifest.side_effect = ValueError("bad manifest")
        with (
            patch.object(engine, "export_platform"),
            patch.object(engine, "archive") as backup,
            self.assertRaises(ValueError),
        ):
            engine.capture(self.root, stream)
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
                engine.maintain(self.root, day, RETENTION)
            calls = cmd.call_args_list
            self.assertEqual(
                [c.args[2] for c in calls[::2]],
                [f"--read-data-subset={n}/4" for n in (1, 2, 3, 4, 1)],
            )
            self.assertIn(engine.COMPLETE, calls[1].args)
            self.assertIn("--prune", calls[1].args)
            for period, count in RETENTION.items():
                self.assertEqual(
                    calls[1].args[calls[1].args.index("--keep-" + period) + 1], count
                )
            cmd.reset_mock()
            cmd.side_effect = RuntimeError()
            with self.assertRaises(RuntimeError):
                engine.maintain(self.root, 65, RETENTION)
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

            @contextmanager
            def fixture_mount(path, objects, stream):
                path.mkdir()
                for name in objects:
                    file = path / name
                    file.write_bytes(stream.read(name, 0, len(data)))
                    os.utime(file, (1000000, 1000000))
                yield

            with (
                patch.object(engine, "object_mount", fixture_mount),
                patch.object(engine, "export_platform"),
            ):
                for name in ("first", "next"):
                    (self.root / name).mkdir()
                    snap = engine.capture(self.root / name, fixture_stream(data))
                    engine.run("restic", "tag", "--set", engine.COMPLETE, snap)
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
            engine.maintain(self.root, 10, RETENTION)
            password.write_text("wrong\n")
            with self.assertRaises(subprocess.CalledProcessError):
                engine.run("restic", "snapshots")
