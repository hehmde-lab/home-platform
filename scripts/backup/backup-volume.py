#!/usr/bin/python3
"""Enroll one removable disk, dispatch its attach event, and guard backup access."""

import json
import os
import re
import secrets
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

import backup_drive

CONFIG = Path("/etc/home-platform/backup")
MARKER = CONFIG / "drive.json"
KEY = CONFIG / "luks-key"
PASSWORD = CONFIG / "restic-password"
MOUNT = Path("/srv/home-platform-backup")
REPOSITORY = MOUNT / "restic"
LIBEXEC = Path("/usr/local/libexec/home-platform")
MAPPER = Path("/dev/mapper/home-platform-backup")
UNPLUGGED = 75


def run(*args):
    subprocess.run(args, check=True)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def check_target(device, confirmation):
    if device.parent != Path("/dev/disk/by-id") or not device.is_symlink():
        raise ValueError("Specify a persistent /dev/disk/by-id/ disk link.")
    run("udevadm", "settle")
    disks = json.loads(
        output(
            "lsblk",
            "--json",
            "--bytes",
            "--tree",
            "--output",
            "NAME,TYPE,TRAN,SIZE,RO,FSTYPE,MOUNTPOINTS",
            device,
        )
    )["blockdevices"]
    if len(disks) != 1:
        raise ValueError("Expected one disk.")
    disk = disks[0]
    if disk["type"] != "disk" or disk["tran"] != "usb":
        raise ValueError("Only whole USB disks can be enrolled.")
    if confirmation != f"{device.name}:{disk['size']}":
        raise ValueError(
            "Erase confirmation must match the disk ID and exact byte size."
        )
    partitions = disk.get("children", [])
    if any(child["type"] != "part" or child.get("children") for child in partitions):
        raise ValueError("Disk has active holders.")
    for node in [disk, *partitions]:
        if node["ro"] or any(node["mountpoints"]):
            raise ValueError("Refusing a mounted, swap or read-only disk.")
        if node["fstype"] not in (None, "ntfs", "exfat", "vfat", "ext4"):
            raise ValueError("Refusing encrypted, pooled or unknown storage.")
    return disk["size"]


def check_mountpoint():
    if MOUNT.is_symlink() or MOUNT.is_mount() or os.path.lexists(MAPPER):
        raise ValueError("Backup mapper or mountpoint already in use.")
    MOUNT.mkdir(mode=0o700, exist_ok=True)
    if any(MOUNT.iterdir()):
        raise ValueError("Backup mountpoint must be empty.")


@contextmanager
def volume(device, initialize=False):
    run("cryptsetup", "open", "--key-file", KEY, device, MAPPER.name)
    try:
        if initialize:
            run("mkfs.ext4", "-m", "1", MAPPER)
        run("mount", "-t", "ext4", "-o", "nodev,nosuid,noexec", MAPPER, MOUNT)
        try:
            if not MOUNT.is_mount() or MOUNT.stat().st_dev != MAPPER.stat().st_rdev:
                raise ValueError("Expected encrypted backup volume is not mounted.")
            MOUNT.chmod(0o700)
            yield
            run("sync", "-f", MOUNT)
        finally:
            run("umount", MOUNT)
    finally:
        run("cryptsetup", "close", MAPPER.name)


def enroll(device, confirmation):
    check_mountpoint()
    size = check_target(device, confirmation)
    # Exclusive creation prevents any rerun, including after partial formatting.
    CONFIG.mkdir(mode=0o700, parents=True)
    KEY.write_bytes(secrets.token_bytes(64))
    PASSWORD.write_text(secrets.token_hex(32) + "\n")
    run("sync", "-f", CONFIG)
    check_target(device, confirmation)
    run("wipefs", "--lock=yes", "--all", device)
    run("udevadm", "settle")
    run(
        "cryptsetup",
        "luksFormat",
        "--batch-mode",
        "--type",
        "luks2",
        "--key-file",
        KEY,
        device,
    )
    uuid = output("cryptsetup", "luksUUID", device)
    with volume(device, initialize=True):
        run("restic", "init", "--repository-version", "2")
        repository = repository_id()
    MARKER.write_text(
        json.dumps(
            {
                "device": str(device),
                "size": size,
                "uuid": uuid,
                "repository": repository,
            }
        )
    )
    print("Store a separate, protected offline copy of /etc/home-platform/backup.")


def configuration():
    for path in (CONFIG, MARKER, KEY, PASSWORD):
        stat = path.stat()
        if (
            path.is_symlink()
            or stat.st_uid != 0
            or stat.st_mode & 0o077
            or not stat.st_size
        ):
            raise ValueError(f"Invalid or insecure backup configuration: {path}")
    config = json.loads(MARKER.read_text())
    return Path(config["device"]), str(UUID(config["uuid"])), config["repository"]


def repository_id():
    config = json.loads(output("restic", "--no-cache", "cat", "config"))
    if config["version"] != 2 or not re.fullmatch("[0-9a-f]{64}", config["id"]):
        raise ValueError("Invalid restic v2 repository.")
    return config["id"]


def check_repository(expected):
    if REPOSITORY.is_symlink() or not (REPOSITORY / "config").is_file():
        raise ValueError("Expected restic repository missing.")
    if repository_id() != expected:
        raise ValueError("Repository ID differs from the enrolled backup.")
    fs = os.statvfs(MOUNT)
    if fs.f_bavail * 10 <= fs.f_blocks:
        raise RuntimeError(
            "Backup disk at least 90% full. Review retention and migrate to larger storage."
        )
    if fs.f_bavail * 5 <= fs.f_blocks:
        print(
            "Warning: backup disk at least 80% full. Review retention and plan migration.",
            file=sys.stderr,
        )


def install(args):
    source = Path(__file__).resolve().parent
    scripts = ["backup-volume", "backup-run", "backup-watch"]
    services = [
        "home-platform-backup-watch.service",
        "home-platform-backup-attach.service",
    ]
    files = {name: (source / (name + ".py")).read_text() for name in scripts}
    for module in ("backup_export.py", "backup_drive.py"):
        files[module] = (source / module).read_text()
    units = {name: (source / "systemd" / name).read_text() for name in services}
    if args:
        if (
            len(args) != 4
            or args[0] != "--backup-drive"
            or args[2] != "--confirm-backup-wipe"
        ):
            raise ValueError("Missing explicit drive and erase confirmation.")
        enroll(Path(args[1]), args[3])
    _, uuid, _ = configuration()
    LIBEXEC.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, content in files.items():
        target = LIBEXEC / name
        target.write_text(content)
        target.chmod(0o700)
    for name, content in units.items():
        target = Path("/etc/systemd/system") / name
        target.write_text(content)
        target.chmod(0o644)
    rule = Path("/etc/udev/rules.d/99-home-platform-backup.rules")
    # The USB bridge can become active with no media, then report the disk on
    # change. Keep the oneshot active only while this UUID's link exists.
    rule.write_text(
        'ACTION=="add|change", SUBSYSTEM=="block", ENV{DEVTYPE}=="disk", '
        f'ENV{{ID_FS_UUID}}=="{uuid}", TAG+="systemd", '
        'SYMLINK+="homeplatformbackup", '
        'RUN+="/usr/bin/systemctl --no-block start home-platform-backup-attach.service"\n'
    )
    rule.chmod(0o644)
    run("systemctl", "daemon-reload")
    run("udevadm", "control", "--reload-rules")
    run("systemctl", "enable", services[0])
    run("systemctl", "restart", services[0])


def attach():
    # A stable name makes retries safe if the API accepted the first POST.
    name = f"home-platform-backup-attach-{int(time.time())}"
    for attempt in range(6):
        result = subprocess.run(
            [
                "kubectl",
                "--request-timeout=20s",
                "-n",
                "home-platform-backup",
                "create",
                "job",
                "--from=cronjob/home-platform-backup",
                name,
            ],
            stderr=subprocess.PIPE,
            text=True,
        )
        if result.returncode == 0 or "AlreadyExists" in result.stderr:
            return
        if any(
            err in result.stderr
            for err in ("Forbidden", "Unauthorized", "NotFound", "Invalid")
        ):
            break
        if attempt < 5:
            time.sleep(10)
    raise RuntimeError(
        "Could not create a backup Job. Check K3s and the backup CronJob."
    )


def backup(device, repository):
    check_mountpoint()
    with volume(device):
        try:
            check_repository(repository)
            # ATA code 241 requests 30 minutes. Some USB bridges lack SAT support.
            status = subprocess.run(
                [
                    "smartctl",
                    "-d",
                    "sat",
                    "-n",
                    "standby,0",
                    "-H",
                    "-s",
                    "standby,241",
                    device,
                ]
            ).returncode
            if status:
                print(
                    f"Warning: check disk health or USB SMART support (smartctl status {status}).",
                    file=sys.stderr,
                )
            run(LIBEXEC / "backup-run")
        finally:
            backup_drive.report_usage(device, MOUNT)


def main(args):
    import fcntl

    os.umask(0o077)
    for key in list(os.environ):
        if key.startswith("RESTIC_"):
            del os.environ[key]
    os.environ.update(
        RESTIC_REPOSITORY=str(REPOSITORY),
        RESTIC_PASSWORD_FILE=str(PASSWORD),
        KUBECONFIG="/etc/rancher/k3s/k3s.yaml",
    )
    with open("/run/home-platform-backup.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            # Unlocking the disk can emit another udev change for the same
            # connection. Only the attach oneshot can discard a busy event.
            if args != ["attach"]:
                raise
            print("Backup volume busy. Skipping drive event.")
            return 0
        if args[:1] == ["install"]:
            install(args[1:])
            return 0
        device, uuid, repository = configuration()
        if not device.exists():
            return UNPLUGGED
        if output("cryptsetup", "luksUUID", device) != uuid:
            raise ValueError("Connected drive does not match the enrolled LUKS UUID.")
        if not args:
            backup(device, repository)
        elif args != ["attach"]:
            raise ValueError("Unknown backup operation.")
    # A newly created Job can reach the watcher before kubectl exits.
    if args == ["attach"]:
        attach()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
