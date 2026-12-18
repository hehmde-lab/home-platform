#!/usr/bin/python3
"""Bridge isolated Kubernetes backup requests to one fixed local operation."""

import json
import os
import re
import signal
import socket
import subprocess
import threading

import backup_drive

NAME = "home-platform-backup"
RESULT = "home-platform.hehmde.dev/backup-result"
VOLUME = "/usr/local/libexec/home-platform/backup-volume"
STOP = threading.Event()


def kubectl(*args):
    result = subprocess.run(
        ["kubectl", "-n", NAME, "--request-timeout=10s", *args, "-o", "json"],
        check=True,
        capture_output=True,
        timeout=20,
    )
    return json.loads(result.stdout)


def controller(metadata):
    return next(
        (ref for ref in metadata.get("ownerReferences", []) if ref.get("controller")),
        {},
    )


def approved(pod, job, cron):
    """Require a live controller chain or Atlas's admission-checked clone."""
    source = cron["metadata"]
    child = job["metadata"]
    request = pod["metadata"]
    if (
        any(
            meta.get("namespace") != NAME or meta.get("deletionTimestamp")
            for meta in (source, child, request)
        )
        or source["name"] != NAME
        or cron["spec"].get("suspend")
        or job["spec"].get("suspend")
        or pod["spec"].get("nodeName") != socket.gethostname()
        or pod["status"]["phase"] != "Running"
        or job["spec"]["template"]["spec"]
        != cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    ):
        return False
    parent = controller(request)
    if (
        parent.get("kind") != "Job"
        or parent["name"] != child["name"]
        or parent["uid"] != child["uid"]
    ):
        return False
    owner = controller(child)
    if owner:
        return (
            owner["kind"] == "CronJob"
            and owner["name"] == NAME
            and owner["uid"] == source["uid"]
        )
    labels = child.get("labels", {})
    return (
        source.get("annotations", {}).get("home-platform.hehmde.dev/manual-run")
        == "true"
        and re.fullmatch("atlas-[0-9a-f]{32}", child["name"]) is not None
        and labels.get("home-platform.hehmde.dev/manual-source") == source["uid"]
        and labels.get("home-platform.hehmde.dev/manual-cronjob") == NAME
    )


def mark(meta, state):
    # Optimistic updates prevent claiming a stale request or its replacement.
    metadata = {"uid": meta["uid"], "annotations": {RESULT: state}}
    if state == "running":
        metadata["resourceVersion"] = meta["resourceVersion"]
    kubectl(
        "patch",
        "pod",
        meta["name"],
        "--type=merge",
        "-p",
        json.dumps({"metadata": metadata}),
    )


def dispatch(pod):
    meta = pod["metadata"]
    state = meta.get("annotations", {}).get(RESULT)
    owner = controller(meta)
    if state not in (None, "running") or owner.get("kind") != "Job":
        return
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", owner["name"]):
        return
    job = kubectl("get", "job", owner["name"])
    cron = kubectl("get", "cronjob", NAME)
    if not approved(pod, job, cron):
        mark(meta, "rejected")
        return
    if state == "running":
        # The single synchronous watcher restarted mid-request. Do not replay it.
        mark(meta, "interrupted")
        return
    mark(meta, "running")
    print("Starting backup request", meta["name"], flush=True)
    result = subprocess.run([VOLUME], check=False).returncode
    state = {0: "complete", 75: "drive-disconnected"}.get(result, "failed")
    print("Backup request", meta["name"], state, flush=True)
    mark(meta, state)


def watch_drive():
    # A synchronous backup can run longer than the heartbeat's freshness window.
    presence = None
    while not STOP.is_set():
        presence = backup_drive.report_presence(presence)
        STOP.wait(15)


def main():
    os.environ["KUBECONFIG"] = "/etc/rancher/k3s/k3s.yaml"
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    threading.Thread(target=watch_drive, daemon=True).start()
    while not STOP.is_set():
        try:
            pods = kubectl(
                "get",
                "pods",
                "-l",
                f"app={NAME}",
                "--field-selector=status.phase=Running",
            )
            for pod in pods["items"]:
                if STOP.is_set():
                    break
                dispatch(pod)
        except (
            OSError,
            subprocess.SubprocessError,
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            print("Backup request processing error:", type(exc).__name__, flush=True)
        STOP.wait(15)


if __name__ == "__main__":
    main()
