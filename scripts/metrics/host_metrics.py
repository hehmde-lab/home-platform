"""Publish one timestamped, non-sensitive host sample to local K3s."""

import http.client
import json
import os
import ssl
import time
from datetime import datetime, timezone
from pathlib import Path

FILESYSTEMS = (
    ("System", "/"),
    ("PostgreSQL", "/var/lib/platform/postgres"),
    ("Silo", "/var/lib/platform/silo"),
)
TARGET = "/api/v1/namespaces/platform/configmaps/atlas-host-metrics"


def cpu_ticks():
    lines = Path("/proc/stat").read_text().splitlines()
    # guest/guest_nice already contribute to user/nice. Do not count them twice.
    ticks = [int(value) for value in lines[0].split()[1:9]]
    cores = sum(line.startswith("cpu") and line[3].isdigit() for line in lines)
    return cores, sum(ticks), ticks[3] + ticks[4]


def cpu_sample():
    cores, total, idle = cpu_ticks()
    time.sleep(1)
    current, end, inactive = cpu_ticks()
    if current != cores or not 0 <= inactive - idle <= end - total or end == total:
        return None, current
    return round(cores * (1 - (inactive - idle) / (end - total)), 3), cores


def memory_sample():
    values = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, value = line.split(":", 1)
        if key in ("MemTotal", "MemAvailable"):
            values[key] = int(value.split()[0]) * 1024
    return values["MemTotal"] - values["MemAvailable"], values["MemTotal"]


def cpu_temperature():
    readings = []
    for zone in Path("/sys/class/thermal").glob("thermal_zone*"):
        try:
            kind = (zone / "type").read_text().strip().lower()
            if kind.startswith(("cpu", "soc", "x86_pkg_temp")):
                value = int((zone / "temp").read_text()) / 1000
                if -40 <= value <= 150:
                    readings.append(value)
        except (OSError, ValueError):
            continue
    return max(readings, default=None)


def disks():
    result = []
    seen = set()
    for name, path in FILESYSTEMS:
        try:
            device = os.stat(path).st_dev
            if device in seen:
                continue
            stats = os.statvfs(path)
        except OSError:
            continue
        seen.add(device)
        result.append(
            {
                "Name": name,
                "Used": (stats.f_blocks - stats.f_bfree) * stats.f_frsize,
                "Available": stats.f_bavail * stats.f_frsize,
                "Total": stats.f_blocks * stats.f_frsize,
            }
        )
    return result


def snapshot():
    cpu, cores = cpu_sample()
    used, total = memory_sample()
    return {
        "CPU": cpu,
        "CPUTotal": cores,
        "Memory": used,
        "MemoryTotal": total,
        "TemperatureC": cpu_temperature(),
        "UptimeSeconds": int(float(Path("/proc/uptime").read_text().split()[0])),
        "Disks": disks(),
        "Updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def publish(sample):
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
    token = (credentials / "token").read_text().strip()
    if not token:
        raise RuntimeError("Missing publisher token")
    connection = http.client.HTTPSConnection(
        "127.0.0.1",
        6443,
        timeout=5,
        context=ssl.create_default_context(cafile=credentials / "ca.crt"),
    )
    try:
        connection.request(
            "PATCH",
            TARGET,
            body=json.dumps({"data": {"snapshot.json": json.dumps(sample)}}),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/merge-patch+json",
            },
        )
        status = connection.getresponse().status
        if status != 200:
            raise RuntimeError(f"Host metrics publication failed (HTTP {status})")
    finally:
        connection.close()


if __name__ == "__main__":
    publish(snapshot())
