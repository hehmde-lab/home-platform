#!/usr/bin/python3
"""Stream one application export over kubectl exec. No disk or cluster access."""

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import re
import subprocess
import sys


def silo(config):
    import boto3
    from botocore.config import Config

    address = ipaddress.ip_address(config["silo"])
    host = f"[{address}]" if address.version == 6 else str(address)
    return boto3.client(
        "s3",
        endpoint_url=f"http://{host}:9000",
        aws_access_key_id=config["access"],
        aws_secret_access_key=config["secret"],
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
                # Retain the original opaque names so prior backups remain parents.
                name = hashlib.sha256(
                    json.dumps(record, sort_keys=True).encode()
                ).hexdigest()
                if name in objects:
                    raise ValueError("duplicate object")
                objects[name] = record
    return {"buckets": buckets, "objects": objects}


def add_headers(client, objects):
    for item in objects.values():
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


def read_block(client, item, start, length):
    if not (
        0 <= start < item["size"]
        and 0 < length <= 4 * 1024 * 1024
        and start + length <= item["size"]
    ):
        raise ValueError("invalid object range")
    response = client.get_object(
        Bucket=item["bucket"],
        Key=item["key"],
        IfMatch=item["etag"],
        Range=f"bytes={start}-{start + length - 1}",
    )
    with closing(response["Body"]) as body:
        data = body.read()
    if len(data) != length or response["ETag"] != item["etag"]:
        raise ValueError("object changed during export")
    return data


def send(stream, record):
    stream.write(json.dumps(record).encode() + b"\n")
    stream.flush()


def databases(env):
    raw = subprocess.check_output(
        [
            "psql",
            "-XAt",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "SELECT json_agg(datname ORDER BY datname) FROM pg_database WHERE NOT datistemplate",
        ],
        env=env,
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=120,
    )
    names = json.loads(raw)
    if "postgres" not in names or any(
        not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]*", name) for name in names
    ):
        raise ValueError("unsupported database list")
    return names


def dump(stream, env, name=None):
    # Tee each dump to pg_restore for a full parse before sending its final digest.
    command = (
        ["pg_dump", "-Fc", "-Z0", "-d", name]
        if name
        else ["pg_dumpall", "--globals-only"]
    )
    digest = hashlib.sha256()
    with subprocess.Popen(
        command,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as source:
        with subprocess.Popen(
            ["pg_restore", "--file=/dev/null"] if name else ["cat"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as verify:
            while block := source.stdout.read(1024 * 1024):
                verify.stdin.write(block)
                digest.update(block)
                send(stream, {"bytes": len(block)})
                stream.write(block)
            verify.stdin.close()
            if verify.wait() or source.wait():
                raise RuntimeError("dump validation failed")
    send(stream, {"sha256": digest.hexdigest()})


def serve(reader, writer):
    config = json.loads(reader.readline(16384))
    if config["protocol"] != 1:
        raise ValueError("unsupported protocol")
    client = silo(config)
    env = dict(
        PGHOST=str(ipaddress.ip_address(config["postgres"])),
        PGUSER="postgres",
        PGPASSWORD=config["password"],
        PGCONNECT_TIMEOUT="15",
        PGOPTIONS="-c default_transaction_read_only=on",
        LC_ALL="C.UTF-8",
        PATH="/usr/bin:/bin",
    )
    point = inventory(client)
    point["utc"] = datetime.now(timezone.utc).isoformat()
    point["databases"] = databases(env)
    send(writer, {"protocol": 1, "databases": point["databases"]})
    dump(writer, env)
    for name in point["databases"]:
        dump(writer, env, name)
    # The host takes the matching K3s snapshot before requesting the second list.
    if reader.readline(32) != b"manifest\n":
        raise ValueError("expected platform checkpoint")
    if inventory(client) != {k: point[k] for k in ("buckets", "objects")}:
        raise RuntimeError("Silo changed during database capture")
    add_headers(client, point["objects"])
    send(writer, point)
    while True:
        request = reader.readline(256)
        if request == b"done\n":
            return
        name, offset, length = json.loads(request)
        writer.write(read_block(client, point["objects"][name], offset, length))
        writer.flush()


if __name__ == "__main__":
    try:
        serve(sys.stdin.buffer, sys.stdout.buffer)
    except Exception:
        # Fail closed. Driver messages may include object names or credentials.
        sys.exit(1)
