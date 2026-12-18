"""Host side of the single-use, versioned exporter stream."""

from contextlib import contextmanager
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import secrets
import signal
import subprocess
import time

KUBE = ["kubectl", "-n", "platform"]
NAME = "home-platform-backup-export"
LABEL = {"app.kubernetes.io/name": NAME}
IMAGE = r"ghcr\.io/hehmde-lab/home-platform/backup@sha256:[0-9a-f]{64}"
PERIODS = ("daily", "weekly", "monthly")
CREDENTIALS = Path("/root/home-platform-credentials")
IDLE_COMMAND = [
    "/usr/bin/python3",
    "-c",
    "import signal, sys; signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); signal.pause()",
]


def kube(*args, **kwargs):
    return json.loads(
        subprocess.run(
            [*KUBE, *args, "-o", "json"],
            check=True,
            capture_output=True,
            timeout=180,
            **kwargs,
        ).stdout
    )


def settings():
    resource = kube("get", "podtemplate", NAME)
    owner = resource["metadata"]["annotations"]
    if (
        owner.get("meta.helm.sh/release-name") != "home-platform"
        or owner.get("meta.helm.sh/release-namespace") != "platform"
    ):
        raise ValueError("unexpected exporter owner")
    template = resource["template"]
    annotations = template["metadata"]["annotations"]
    retention = {}
    for period in PERIODS:
        value = annotations[f"home-platform.hehmde.dev/keep-{period}"]
        if not re.fullmatch("[1-9][0-9]{0,3}", value) or int(value) > 3650:
            raise ValueError("unsafe retention")
        retention[period] = value
    return pod_request(template), retention


def check_spec(spec, image):
    (container,) = spec["containers"]
    if (
        not re.fullmatch(IMAGE, image)
        or container["image"] != image
        or container["name"] != "export"
        # The host is upgraded first. Allow only the exact old or new command.
        or container["command"] not in (IDLE_COMMAND, ["sleep", "infinity"])
        or any(
            container.get(k)
            for k in (
                "args",
                "env",
                "envFrom",
                "volumeMounts",
                "volumeDevices",
                "lifecycle",
                "workingDir",
                "stdin",
                "tty",
                "startupProbe",
                "readinessProbe",
                "livenessProbe",
            )
        )
        or any(
            spec.get(k)
            for k in (
                "volumes",
                "initContainers",
                "ephemeralContainers",
                "hostPID",
                "hostIPC",
                "hostNetwork",
                "shareProcessNamespace",
                "hostAliases",
            )
        )
        or spec.get("serviceAccountName", "default") != "default"
        or spec.get("enableServiceLinks") is not False
        or spec.get("automountServiceAccountToken") is not False
        or spec["restartPolicy"] != "Never"
        or spec["activeDeadlineSeconds"] != 86400
        or spec["securityContext"]
        != dict(
            runAsUser=65532,
            runAsGroup=65532,
            runAsNonRoot=True,
            seccompProfile={"type": "RuntimeDefault"},
        )
        or container["securityContext"]
        != dict(
            allowPrivilegeEscalation=False,
            capabilities={"drop": ["ALL"]},
            readOnlyRootFilesystem=True,
        )
    ):
        raise ValueError("unsafe exporter Pod")


def pod_request(template):
    # Do not pass arbitrary template annotations, service accounts, runtime
    # options or sidecars to a privileged Kubernetes client.
    spec = template["spec"]
    image = spec["containers"][0]["image"]
    check_spec(spec, image)
    if (
        template["metadata"]["labels"] != LABEL
        or spec["nodeSelector"].get("home-platform/storage") != "true"
        or spec["imagePullSecrets"] != [{"name": "ghcr-pull"}]
    ):
        raise ValueError("unexpected exporter configuration")
    allowed = (
        "restartPolicy",
        "activeDeadlineSeconds",
        "automountServiceAccountToken",
        "enableServiceLinks",
        "nodeSelector",
        "imagePullSecrets",
        "securityContext",
    )
    container = spec["containers"][0]
    safe = {k: spec[k] for k in allowed}
    safe["containers"] = [
        {
            k: container[k]
            for k in (
                "image",
                "name",
                "command",
                "securityContext",
                "resources",
                "imagePullPolicy",
            )
        }
    ]
    return dict(
        apiVersion="v1",
        kind="Pod",
        spec=safe,
        metadata=dict(name=f"{NAME}-{secrets.token_hex(12)}", labels=LABEL),
    )


def connection():
    def address(name):
        return str(
            ipaddress.ip_address(kube("get", "service", name)["spec"]["clusterIP"])
        )

    def credential(name):
        value = (CREDENTIALS / name).read_text().rstrip("\n")
        if not value:
            raise ValueError("missing export credential")
        return value

    return dict(
        protocol=1,
        postgres=address("postgres"),
        silo=address("silo"),
        password=credential("POSTGRES_PASSWORD"),
        access=credential("MINIO_ROOT_USER"),
        secret=credential("MINIO_ROOT_PASSWORD"),
    )


def delete_pod(name, uid, *, terminal=False):
    options = {
        "apiVersion": "v1",
        "kind": "DeleteOptions",
        "preconditions": {"uid": uid},
    }
    if terminal:
        options["gracePeriodSeconds"] = 0
    subprocess.run(
        [
            *KUBE,
            "delete",
            "--raw",
            f"/api/v1/namespaces/platform/pods/{name}",
            "-f",
            "-",
        ],
        input=json.dumps(options).encode(),
        check=True,
        timeout=30,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def lookup(name):
    response = subprocess.check_output(
        [
            *KUBE,
            "get",
            "pod",
            name,
            "--ignore-not-found",
            "--request-timeout=5s",
            "-o",
            "json",
        ],
        timeout=10,
    )
    return json.loads(response) if response.strip() else None


def remove(name, uid, *, deleting=False):
    # The platform's admission policies can block kubelet's final DELETE.
    # Never shorten the grace period of an active or replacement Pod.
    if not re.fullmatch(NAME + "-[0-9a-f]{24}", name) or not uid:
        raise ValueError("invalid cleanup identity")
    deadline = time.monotonic() + 60
    finalized = False
    submit = not deleting
    while time.monotonic() < deadline:
        if submit:
            try:
                delete_pod(name, uid, terminal=finalized)
            except subprocess.CalledProcessError:
                # A concurrent delete may have completed between requests.
                pod = lookup(name)
                if pod and pod["metadata"]["uid"] == uid:
                    raise
                return
            submit = False
        pod = lookup(name)
        if pod is None or pod["metadata"]["uid"] != uid:
            return
        if (
            not finalized
            and pod["metadata"].get("deletionTimestamp")
            and pod.get("status", {}).get("phase") in ("Succeeded", "Failed")
        ):
            finalized = True
            submit = True
            continue
        time.sleep(1)
    raise TimeoutError("exporter Pod deletion did not complete")


def reap():
    # The host volume lock spans this function and the entire capture. A
    # crash or a lost create acknowledgement can leave an idle Pod behind.
    pods = kube("get", "pods", "-l", "app.kubernetes.io/name=" + NAME)
    for pod in pods["items"]:
        meta = pod["metadata"]
        if meta.get("labels") == LABEL and re.fullmatch(
            NAME + "-[0-9a-f]{24}", meta["name"]
        ):
            remove(
                meta["name"], meta["uid"], deleting=bool(meta.get("deletionTimestamp"))
            )


@contextmanager
def worker(request):
    reap()
    name = request["metadata"]["name"]
    try:
        created = kube("create", "-f", "-", input=json.dumps(request).encode())
    except (ValueError, subprocess.SubprocessError):
        reap()
        raise
    try:
        ready = kube("wait", "--for=condition=Ready", "--timeout=150s", f"pod/{name}")
        if (
            ready["metadata"]["uid"] != created["metadata"]["uid"]
            or ready["metadata"]["name"] != name
            or ready["metadata"]["labels"] != LABEL
            or ready["metadata"].get("deletionTimestamp")
        ):
            raise ValueError("exporter identity changed")
        expected = request["spec"]["containers"][0]
        check_spec(ready["spec"], expected["image"])
        if ready["spec"]["containers"][0]["command"] != expected["command"]:
            raise ValueError("exporter command changed")
        with subprocess.Popen(
            [
                *KUBE,
                "exec",
                "-i",
                name,
                "-c",
                "export",
                "--",
                "/usr/bin/python3",
                "/app/export.py",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as proc:
            try:
                stream = Stream(proc.stdin, proc.stdout)
                stream.send(connection())
                yield stream
                proc.stdin.write(b"done\n")
                proc.stdin.close()
                if proc.wait(timeout=30):
                    raise RuntimeError("exporter exited unsuccessfully")
            finally:
                if proc.poll() is None:
                    proc.kill()
    finally:
        remove(name, created["metadata"]["uid"])


class Stream:
    def __init__(self, writer, reader):
        self.writer, self.reader = writer, reader

    def send(self, record):
        self.writer.write(json.dumps(record).encode() + b"\n")
        self.writer.flush()

    def receive(self, size=None):
        # An interrupted exec must fail rather than hang with the disk unlocked.
        def expired(*_):
            raise TimeoutError("exporter stalled")

        previous = signal.signal(signal.SIGALRM, expired)
        signal.alarm(3600)
        try:
            if size is None:
                line = self.reader.readline(256 * 1024 * 1024)
                if not line.endswith(b"\n"):
                    raise ValueError("missing control frame")
                return json.loads(line)
            data = self.reader.read(size)
            if len(data) != size:
                raise ValueError("short payload")
            return data
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)

    def dump(self, path):
        digest = hashlib.sha256()
        with path.open("xb") as output:
            while True:
                record = self.receive()
                if "sha256" in record:
                    if not output.tell() or record["sha256"] != digest.hexdigest():
                        raise ValueError("corrupt database export")
                    return
                size = record["bytes"]
                if type(size) is not int or not 1 <= size <= 1024 * 1024:
                    raise ValueError("bad dump block length")
                block = self.receive(size)
                digest.update(block)
                output.write(block)

    def databases(self, directory):
        header = self.receive()
        names = header["databases"]
        if (
            header["protocol"] != 1
            or not isinstance(names, list)
            or "postgres" not in names
            or any(
                not re.fullmatch("[A-Za-z0-9_][A-Za-z0-9_-]{0,62}", n) for n in names
            )
        ):
            raise ValueError("invalid database list")
        directory.mkdir()
        self.dump(directory / "globals.sql")
        for name in names:
            self.dump(directory / f"{name}.dump")
        return names

    def manifest(self, databases):
        self.writer.write(b"manifest\n")
        self.writer.flush()
        point = self.receive()
        if point["databases"] != databases:
            raise ValueError("database inventory changed")
        for name, item in point["objects"].items():
            record = {k: item[k] for k in ("key", "bucket", "etag", "modified", "size")}
            if (
                name
                != hashlib.sha256(
                    json.dumps(record, sort_keys=True).encode()
                ).hexdigest()
                or type(item["size"]) is not int
                or not 0 <= item["size"] < 2**63
                or item["bucket"] not in point["buckets"]
            ):
                raise ValueError("invalid object manifest")
        return point

    def read(self, name, start, length):
        self.send([name, start, length])
        return self.receive(length)
