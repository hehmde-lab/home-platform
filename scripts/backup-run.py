#!/usr/bin/python3
"""Single-node Home Platform recovery point. Called only by the volume guard."""

import errno
import hashlib
import ipaddress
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
KUBE = ["kubectl", "-n", "platform"]
POSTGRES = [*KUBE, "exec", "deploy/postgres", "--"]
COMPLETE = "platform-complete"
PENDING = "platform-pending"


def run(*args, timeout=300, **kwargs):
    # Even tool errors can include customer data, object names or credentials.
    kwargs.setdefault("stdout", subprocess.PIPE)
    return subprocess.run(
        args, check=True, timeout=timeout, stderr=subprocess.DEVNULL, **kwargs
    ).stdout


def silo():
    import boto3
    from botocore.config import Config

    address = ipaddress.ip_address(
        run(
            *KUBE, "get", "service", "silo", "-o", "jsonpath={.spec.clusterIP}"
        ).decode()
    )
    host = f"[{address}]" if address.version == 6 else str(address)
    return boto3.client(
        "s3",
        endpoint_url=f"http://{host}:9000",
        aws_access_key_id=(CREDENTIALS / "MINIO_ROOT_USER").read_text().rstrip("\n"),
        aws_secret_access_key=(CREDENTIALS / "MINIO_ROOT_PASSWORD")
        .read_text()
        .rstrip("\n"),
        region_name="us-east-1",
        config=Config(
            s3={"addressing_style": "path"},
            signature_version="s3v4",
            proxies={},
            connect_timeout=5,
            read_timeout=60,
            retries={"max_attempts": 3},
        ),
    )


def inventory(client):
    buckets = sorted(item["Name"] for item in client.list_buckets()["Buckets"])
    objects = {}
    pages = client.get_paginator("list_objects_v2")
    for bucket in buckets:
        for page in pages.paginate(Bucket=bucket):
            for obj in page.get("Contents", []):
                record = dict(
                    bucket=bucket,
                    key=obj["Key"],
                    etag=obj["ETag"],
                    size=obj["Size"],
                    modified=obj["LastModified"].isoformat(),
                )
                # Never use an S3 key as a local path. A changed ETag gets a
                # different path even for overwrites within the same second.
                name = hashlib.sha256(
                    json.dumps(record, sort_keys=True).encode()
                ).hexdigest()
                if name in objects:
                    raise ValueError("duplicate object")
                objects[name] = record
    return {"buckets": buckets, "objects": objects}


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
            response = self.client.get_object(
                Bucket=obj["bucket"],
                Key=obj["key"],
                IfMatch=obj["etag"],
                Range=f"bytes={offset}-{end - 1}",
            )
            with closing(response["Body"]) as body:
                data = body.read()
            if len(data) != end - offset or response["ETag"] != obj["etag"]:
                raise OSError(errno.EIO, "object changed")
            start = offset
            self.block = (path, start, data)
        return data[offset - start : offset - start + size]


@contextmanager
def object_mount(path, objects):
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
                ReadOnlyView(silo(), objects),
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


def export_databases(directory):
    directory.mkdir()
    names = json.loads(
        run(
            *POSTGRES,
            "psql",
            "-XAt",
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "SELECT json_agg(datname ORDER BY datname) FROM pg_database WHERE NOT datistemplate",
        )
    )
    if "postgres" not in names:
        raise ValueError("incomplete database inventory")
    with (directory / "globals.sql").open("wb") as out:
        run(*POSTGRES, "pg_dumpall", "-U", "postgres", "--globals-only", stdout=out)
    for name in names:
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]*", name):
            raise ValueError("unsupported database name")
        with (directory / f"{name}.dump").open("w+b") as dump:
            run(
                *POSTGRES,
                "pg_dump",
                "-U",
                "postgres",
                "-Fc",
                "-Z0",
                "-d",
                name,
                stdout=dump,
                timeout=3600,
            )
            dump.seek(0)
            # Consume all input including the data blocks, not just the TOC.
            run(
                *KUBE,
                "exec",
                "-i",
                "deploy/postgres",
                "--",
                "pg_restore",
                "--file=/dev/null",
                stdin=dump,
                timeout=3600,
            )
    return names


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
    run("restic", "tag", "--set", COMPLETE, snapshot)


def maintain(volume, today):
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
        "14",
        "--keep-weekly",
        "8",
        "--keep-monthly",
        "6",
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


def capture(directory):
    export = directory / "export"
    export.mkdir()
    client = silo()
    print("Inventorying Silo and exporting PostgreSQL", flush=True)
    point = inventory(client)
    point["utc"] = datetime.now(timezone.utc).isoformat()
    point["databases"] = export_databases(export / "postgres")
    print("Capturing SQLite, credentials and platform configuration", flush=True)
    export_platform(export)
    if inventory(client) != {k: point[k] for k in ("buckets", "objects")}:
        raise ValueError("Silo changed during database capture")
    validate_sources(point)
    for item in point["objects"].values():
        headers = client.head_object(
            Bucket=item["bucket"], Key=item["key"], IfMatch=item["etag"]
        )
        if headers["ETag"] != item["etag"] or headers["ContentLength"] != item["size"]:
            raise ValueError("object changed after inventory")
        item["headers"] = {
            key: headers[key]
            for key in (
                "ContentType",
                "ContentEncoding",
                "ContentDisposition",
                "CacheControl",
                "ContentLanguage",
                "Metadata",
            )
            if key in headers
        }
    (export / "manifest.json").write_text(json.dumps(point, sort_keys=True))
    with (export / "SHA256SUMS").open("w") as hashes:
        for path in sorted(export.rglob("*")):
            if (
                path != export / "SHA256SUMS"
                and not path.is_symlink()
                and path.is_file()
            ):
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                hashes.write(f"{digest}  {path.relative_to(export)}\n")
    print("Saving compressed encrypted snapshot", flush=True)
    with object_mount(directory / "objects", point["objects"]):
        archive(directory, point["objects"])


def main():
    os.umask(0o077)
    if not VOLUME.is_mount() or os.environ["RESTIC_REPOSITORY"] != str(
        VOLUME / "restic"
    ):
        raise ValueError("backup volume missing")
    # Restrict all staging and restic scratch files to the encrypted filesystem.
    os.environ.update(TMPDIR=str(VOLUME), RESTIC_CACHE_DIR=str(VOLUME / ".cache"))
    run("restic", "cat", "config")
    with tempfile.TemporaryDirectory(dir=VOLUME, prefix=".capture-") as temp:
        capture(Path(temp))
    maintain(VOLUME, datetime.now(timezone.utc).date().toordinal())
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
