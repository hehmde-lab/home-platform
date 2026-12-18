#!/usr/bin/python3
"""Single-node Home Platform recovery point. Called only by the volume guard."""

import errno
import hashlib
import backup_export
import json
import os
from contextlib import closing, contextmanager
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

VOLUME = Path("/srv/home-platform-backup")
CREDENTIALS = Path("/root/home-platform-credentials")
SERVER = Path("/var/lib/rancher/k3s/server")
COMPLETE = "platform-complete"
PENDING = "platform-pending"


def run(*args, timeout=300, **kwargs):
    # Even tool errors can include customer data, object names or credentials.
    kwargs.setdefault("stdout", subprocess.PIPE)
    return subprocess.run(
        args, check=True, timeout=timeout, stderr=subprocess.DEVNULL, **kwargs
    ).stdout


class ObjectView:
    """Read-only, flat view of the captured object versions. No media mirror."""

    def __init__(self, client, objects):
        self.client, self.objects = client, objects
        self.block = (None, 0, b"")

    def readdir(self, path, fh):
        return [".", "..", *self.objects]

    def getattr(self, path, fh=None):
        if path == "/":
            return dict(st_mode=stat.S_IFDIR | 0o500, st_nlink=2)
        obj = self.objects.get(path[1:])
        if obj is None:
            raise OSError(errno.ENOENT, "missing object")
        timestamp = datetime.fromisoformat(obj["modified"]).timestamp()
        return dict(
            st_mode=stat.S_IFREG | 0o400,
            st_nlink=1,
            st_size=obj["size"],
            st_mtime=timestamp,
            st_ctime=timestamp,
        )

    def read(self, path, size, offset, fh):
        obj = self.objects[path[1:]]
        size = min(size, obj["size"] - offset)
        if size <= 0:
            return b""
        previous, start, data = self.block
        if previous != path or offset < start or offset + size > start + len(data):
            end = min(obj["size"], offset + max(size, 4 * 1024 * 1024))
            data = self.client.read(path[1:], offset, end - offset)
            if len(data) != end - offset:
                raise OSError(errno.EIO, "short object stream")
            start = offset
            self.block = (path, start, data)
        return data[offset - start : offset - start + size]


@contextmanager
def object_mount(path, objects, stream):
    from fusepy import FUSE, Operations

    class ReadOnlyView(ObjectView, Operations):
        pass

    path.mkdir(mode=0o700)
    pid = os.fork()
    if not pid:
        try:
            # libfuse logs exceptions including paths. Propagate failure as EIO only.
            with open(os.devnull, "w") as sink:
                os.dup2(sink.fileno(), 2)
            FUSE(
                ReadOnlyView(stream, objects),
                str(path),
                foreground=True,
                nothreads=True,
                ro=True,
                nodev=True,
                nosuid=True,
                noexec=True,
            )
        finally:
            os._exit(1)
    try:
        for _ in range(300):
            if path.is_mount():
                break
            time.sleep(0.1)
        else:
            raise TimeoutError("S3 view unavailable")
        yield
    finally:
        try:
            if path.is_mount():
                run("umount", str(path), timeout=15)
        finally:
            try:
                os.kill(pid, 9)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)


def sqlite_copy(source, destination):
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        with closing(sqlite3.connect(destination)) as copy:
            db.backup(copy, pages=1024)
            if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("corrupt SQLite snapshot")


def export_platform(directory):
    # K3s stores the Helm releases, policies, bootstrap state and Secrets together.
    source = SERVER / "db/state.db"
    if not source.is_file() or (SERVER / "db/etcd").exists():
        raise ValueError("expected single-node SQLite")
    files = [SERVER / "token", SERVER / "cred/encryption-config.json"]
    for file in files:
        shutil.copyfile(file, directory / file.name)
    sqlite_copy(source, directory / "state.db")
    if any(file.read_bytes() != (directory / file.name).read_bytes() for file in files):
        raise ValueError("keys rotated during snapshot")
    shutil.copytree(CREDENTIALS, directory / "credentials", symlinks=True)
    shutil.copytree("/etc/rancher/k3s", directory / "k3s", symlinks=True)
    for conf in ("k3s.service", "k3s.service.env", "k3s.service.d"):
        path = Path("/etc/systemd/system") / conf
        if path.is_file():
            shutil.copyfile(path, directory / conf)
        elif path.is_dir():
            shutil.copytree(path, directory / conf, symlinks=True)
    (directory / "helm.json").write_bytes(run("helm", "list", "-A", "-o", "json"))
    (directory / "version.txt").write_bytes(run("k3s", "--version"))


def archive(directory, objects):
    result = run(
        "restic",
        "backup",
        "--json",
        "--compression",
        "auto",
        "--ignore-inode",
        # Each staging directory is unique, but the two relative trees are
        # stable. Reuse unchanged object files across different run paths.
        "--group-by",
        "host",
        "--tag",
        PENDING,
        "--read-concurrency",
        "1",
        "export",
        "objects",
        cwd=directory,
        timeout=86400,
    )
    snapshot = json.loads(result.splitlines()[-1])["snapshot_id"]
    if not re.fullmatch("[0-9a-f]{64}", snapshot):
        raise ValueError("missing snapshot")
    # Detect a vanished mount or incomplete source before marking a point usable.
    entries = run("restic", "ls", "--json", snapshot, "/objects", timeout=3600)
    files = {}
    for line in entries.splitlines():
        entry = json.loads(line)
        if entry.get("type") == "file":
            files[entry["name"]] = entry.get("size", 0)
    if files != {name: obj["size"] for name, obj in objects.items()}:
        raise ValueError("incomplete repository snapshot")
    return snapshot


def maintain(volume, today, retention):
    marker = volume / ".last-check"
    last, part = map(int, marker.read_text().split()) if marker.exists() else (0, 0)
    if today - last < 7:
        return
    print("Checking repository and rotating retention", flush=True)
    run("restic", "check", f"--read-data-subset={part + 1}/4", timeout=86400)
    run(
        "restic",
        "forget",
        "--tag",
        COMPLETE,
        "--group-by",
        "host",
        "--keep-daily",
        retention["daily"],
        "--keep-weekly",
        retention["weekly"],
        "--keep-monthly",
        retention["monthly"],
        "--keep-tag",
        "reviewed-removal",
        "--prune",
        timeout=86400,
    )
    temp = marker.with_suffix(".new")
    temp.write_text(f"{today} {(part + 1) % 4}\n")
    temp.replace(marker)


def validate_sources(point):
    """Do not rotate out good media after a mount or provisioning failure."""
    snapshots = json.loads(run("restic", "snapshots", "--json", "--tag", COMPLETE))
    if not snapshots:
        return
    latest = max(snapshots, key=lambda s: datetime.fromisoformat(s["time"]))
    if "reviewed-removal" in latest["tags"]:
        return
    prior = json.loads(run("restic", "dump", latest["id"], "/export/manifest.json"))

    def counts(manifest):
        return Counter(item["bucket"] for item in manifest["objects"].values())

    before, after = counts(prior), counts(point)
    if (
        set(prior["buckets"]) - set(point["buckets"])
        or set(prior["databases"]) - set(point["databases"])
        or any(after[key] * 2 < count for key, count in before.items())
    ):
        print(
            "Source loss detected. Review the previous recovery point before retrying.",
            file=sys.stderr,
        )
        raise ValueError("inventory loss")


def capture(directory, stream):
    export = directory / "export"
    export.mkdir()
    print("Receiving validated application dumps", flush=True)
    databases = stream.databases(export / "postgres")
    print("Capturing SQLite, credentials and platform configuration", flush=True)
    export_platform(export)
    point = stream.manifest(databases)
    validate_sources(point)
    (export / "manifest.json").write_text(json.dumps(point, sort_keys=True))
    with (export / "SHA256SUMS").open("w") as hashes:
        for path in sorted(export.rglob("*")):
            if (
                path != export / "SHA256SUMS"
                and not path.is_symlink()
                and path.is_file()
            ):
                with path.open("rb") as source:
                    digest = hashlib.file_digest(source, "sha256").hexdigest()
                hashes.write(f"{digest}  {path.relative_to(export)}\n")
    print("Saving compressed encrypted snapshot", flush=True)
    with object_mount(directory / "objects", point["objects"], stream):
        return archive(directory, point["objects"])


def main():
    os.umask(0o077)
    if not VOLUME.is_mount() or os.environ["RESTIC_REPOSITORY"] != str(
        VOLUME / "restic"
    ):
        raise ValueError("backup volume missing")
    # Restrict all staging and restic scratch files to the encrypted filesystem.
    os.environ.update(TMPDIR=str(VOLUME), RESTIC_CACHE_DIR=str(VOLUME / ".cache"))
    run("restic", "cat", "config")
    print("Checking the chart's exporter template and retention", flush=True)
    request, retention = backup_export.settings()
    with tempfile.TemporaryDirectory(dir=VOLUME, prefix=".capture-") as temp:
        with backup_export.worker(request) as stream:
            snapshot = capture(Path(temp), stream)
    # A failed exec, torn-down stream or failed Pod cleanup cannot promote a point.
    run("restic", "tag", "--set", COMPLETE, snapshot)
    maintain(VOLUME, datetime.now(timezone.utc).date().toordinal(), retention)
    print("Backup complete", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            f"Backup failed ({type(exc).__name__}). Check the last phase.",
            file=sys.stderr,
        )
        sys.exit(1)
