"""Publish non-sensitive disk readings for Atlas without polling a sleeping HDD."""

import json
import os
from pathlib import Path
import subprocess
import time
from uuid import UUID

NAME = "home-platform-backup"
MARKER = Path("/etc/home-platform/backup/drive.json")


def timestamp():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def publish(**samples):
    # The request namespace's fixed deny policy is already visible to Atlas.
    # Updating the CronJob would invalidate pending manual run confirmations.
    annotations = [
        f"home-platform.hehmde.dev/backup-{key}={json.dumps(value)}"
        for key, value in samples.items()
    ]
    subprocess.run(
        [
            "kubectl",
            "-n",
            NAME,
            "--request-timeout=5s",
            "annotate",
            "networkpolicy",
            NAME,
            "--overwrite",
            *annotations,
        ],
        capture_output=True,
        check=True,
        timeout=10,
    )


def report_presence(previous):
    """Compare udev links only. Refresh on changes and every ten minutes."""
    try:
        config = json.loads(MARKER.read_text())
        device = Path(config["device"])
        uuid = Path("/dev/disk/by-uuid") / str(UUID(config["uuid"]))
        present = device.is_block_device() and uuid.exists() and device.samefile(uuid)
        now = time.monotonic()
        if not previous or previous[0] != present or now - previous[1] >= 600:
            publish(
                drive={
                    "Status": "Connected" if present else "Disconnected",
                    "ObservedAt": timestamp(),
                }
            )
            return present, now
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        print("Warning: unable to report backup drive presence.", flush=True)
    return previous


def temperature(device):
    try:
        result = subprocess.run(
            ["smartctl", "-d", "sat", "-n", "standby", "-A", "-j", device],
            capture_output=True,
            timeout=10,
        )
        current = json.loads(result.stdout)["temperature"]["current"]
        if type(current) is int and -40 <= current <= 125:
            return current
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        pass  # USB bridges without SMART retain the last recorded temperature.


def report_usage(device, mount):
    """Only invoked inside the verified LUKS mount, after backup activity."""
    try:
        if not mount.is_mount():
            return
        fs = os.statvfs(mount)
        capacity = {
            "UsedBytes": (fs.f_blocks - fs.f_bfree) * fs.f_frsize,
            "AvailableBytes": fs.f_bavail * fs.f_frsize,
            "CapacityAt": timestamp(),
        }
        current = temperature(device)
        if current is None:
            publish(capacity=capacity)
        else:
            publish(
                capacity=capacity,
                temperature={"TemperatureC": current, "TemperatureAt": timestamp()},
            )
    except (OSError, subprocess.SubprocessError):
        print("Warning: unable to report backup drive readings.", flush=True)
