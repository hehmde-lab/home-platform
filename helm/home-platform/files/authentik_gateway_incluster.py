"""In-cluster transport for the Authentik gateway reconciler.

This module is inert until an administrator-controlled Job calls reconcile().
Kubernetes API access is deliberately limited to the registration and fixed lock.
"""

import argparse
import hashlib
import json
import os
import re
import ssl
import stat
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import authentik_gateway as gateway


NAMESPACE = "platform"
SLOT = "platform-application-registration"
LOCK = gateway.LOCK
EVIDENCE = "platform-authentik-reconciler-evidence"
KUBE_BASE = "https://kubernetes.default.svc"
AUTH_BASE = "http://platform-authentik.platform.svc.cluster.local:9000/api/v3/"
SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")


def projected_token(path, *, private=False):
    """Read a Kubernetes projected token; projected files are normally symlinks."""
    try:
        with Path(path).open("rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or (private and info.st_mode & 0o027):
                raise ValueError()
            data = source.read(4097)
        if len(data) > 4096:
            raise ValueError()
        token = data.decode("ascii").rstrip("\r\n")
        if not token or any(not 33 <= ord(c) <= 126 for c in token):
            raise ValueError()
        return token
    except (OSError, UnicodeError, ValueError):
        raise gateway.ReconciliationError("cannot read projected API token") from None


class KubernetesAPI:
    def __init__(self, token_path=SA_DIR / "token", ca_path=SA_DIR / "ca.crt"):
        self.token_path = token_path
        try:
            context = ssl.create_default_context(cafile=str(ca_path))
        except (OSError, ssl.SSLError):
            raise gateway.ReconciliationError("cannot load Kubernetes API CA") from None
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), gateway.NoRedirect(), urllib.request.HTTPSHandler(context=context))

    def request(self, path, method="GET", body=None, *, missing_ok=False):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(KUBE_BASE + path, data=data, method=method,
            headers={"Authorization": "Bearer " + projected_token(self.token_path),
                     "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with self.opener.open(req, timeout=20) as response:
                data = response.read(2_000_001)
                if len(data) > 2_000_000:
                    raise ValueError()
                obj = json.loads(data)
                if not isinstance(obj, dict):
                    raise ValueError()
                return obj
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and missing_ok:
                return None
            raise gateway.ReconciliationError(f"Kubernetes API request failed (HTTP {exc.code})") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise gateway.ReconciliationError("Kubernetes API request failed") from None

    def slot(self):
        obj = self.request(f"/api/v1/namespaces/{NAMESPACE}/configmaps/{SLOT}")
        data = obj.get("data", {})
        content = data.get("application.yaml") if isinstance(data, dict) else None
        if not isinstance(content, str) or not content:
            raise gateway.ReconciliationError("registration slot has no blueprint")
        metadata = obj.get("metadata", {})
        if not metadata.get("uid") or not metadata.get("resourceVersion"):
            raise gateway.ReconciliationError("registration slot lacks Kubernetes identity")
        return content, metadata["uid"], metadata["resourceVersion"]

    def evidence(self, data):
        path = f"/api/v1/namespaces/{NAMESPACE}/configmaps/{EVIDENCE}"
        old = self.request(path, missing_ok=True)
        metadata = {"name": EVIDENCE, "namespace": NAMESPACE}
        if old is not None:
            version = old.get("metadata", {}).get("resourceVersion")
            if not version:
                raise gateway.ReconciliationError("verification evidence lacks Kubernetes identity")
            metadata["resourceVersion"] = version
        body = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": metadata, "data": data}
        self.request(path if old is not None else f"/api/v1/namespaces/{NAMESPACE}/configmaps",
                     "PUT" if old is not None else "POST", body)
        observed = self.request(path)
        if observed.get("data") != data:
            raise gateway.ReconciliationError("verification evidence could not be confirmed")


class InClusterLock:
    def __init__(self, kube):
        self.kube, self.retain = kube, False
        self.uid = self.version = None

    def __enter__(self):
        obj = self.kube.request(f"/api/v1/namespaces/{NAMESPACE}/configmaps", "POST", {
            "apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": LOCK, "namespace": NAMESPACE}, "data": {"owner": str(uuid.uuid4())}})
        meta = obj.get("metadata", {})
        self.uid, self.version = meta.get("uid"), meta.get("resourceVersion")
        if not self.uid or not self.version:
            raise gateway.ReconciliationError("outpost lock has invalid identity; inspect it before retrying")
        return self

    def __exit__(self, exc_type, exc, tb):
        if not self.retain:
            options = {"apiVersion": "v1", "kind": "DeleteOptions",
                       "preconditions": {"uid": self.uid, "resourceVersion": self.version}}
            self.kube.request(f"/api/v1/namespaces/{NAMESPACE}/configmaps/{LOCK}", "DELETE", options)
        return False


class InClusterAuthentik(gateway.API):
    def __init__(self, token_path):
        self.base = AUTH_BASE
        self.token = projected_token(token_path, private=True)
        self.process = _Running()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), gateway.NoRedirect())


class _Running:
    def poll(self):
        return None


def reconcile(kube, api, slug, origin, expected_sha256, release, namespace, revision, timeout=300):
    """Verify the live slot and Authentik state, then reconcile the shared outpost."""
    def expected_slot():
        content, uid, version = kube.slot()
        if hashlib.sha256(content.encode("utf-8")).hexdigest() != expected_sha256:
            raise gateway.ReconciliationError("registration does not match the expected blueprint")
        return content, uid, version

    content, uid, version = expected_slot()
    try:
        runner_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        verifier_hash = hashlib.sha256(Path(gateway.__file__).read_bytes()).hexdigest()
    except OSError:
        raise gateway.ReconciliationError("cannot verify reconciler executable files") from None
    evidence = {"state": "pending", "sha256": expected_sha256, "slug": slug, "origin": origin,
                "slot-uid": uid, "slot-resource-version": version, "release": release,
                "namespace": namespace, "revision": revision, "runner-sha256": runner_hash,
                "verifier-sha256": verifier_hash, "provider-id": "", "outpost-id": ""}
    with InClusterLock(kube) as lock:
        lock.retain = True
        kube.evidence(evidence)
        lock.retain = False
        if expected_slot() != (content, uid, version):
            raise gateway.ReconciliationError("registration changed during reconciliation")
        gateway.preflight(api)
        gateway.wait_for_import(api, slug, origin, content, timeout)
        provider = gateway.verify_import(api, slug, origin, content)
        gateway.reconcile_outpost(api, lock, provider)
        outpost = gateway.unique(api.listing("outposts/instances/", name__iexact="authentik Embedded Outpost"),
                                 "name", "authentik Embedded Outpost")
        if (outpost.get("type") != "proxy" or not isinstance(outpost.get("pk"), str)
                or not re.fullmatch(r"[0-9a-fA-F-]{36}", outpost["pk"])
                or not isinstance(outpost.get("providers"), list)
                or type(provider) is not int or provider <= 0 or provider not in outpost["providers"]):
            raise gateway.ReconciliationError("outpost assignment could not be verified")
        if expected_slot() != (content, uid, version):
            raise gateway.ReconciliationError("registration changed during reconciliation")
        lock.retain = True
        kube.evidence({**evidence, "state": "verified", "provider-id": str(provider),
                       "outpost-id": outpost["pk"].lower()})
        lock.retain = False


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify and reconcile an Authentik application registration")
    parser.add_argument("--slug", required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--blueprint-sha256", required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args(argv)
    if (not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.slug) or len(args.slug) > 48
            or not re.fullmatch(r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+ts\.net", args.origin)
            or not re.fullmatch(r"[a-f0-9]{64}", args.blueprint_sha256)
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,51}[a-z0-9])?", args.release)
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", args.namespace)
            or not re.fullmatch(r"[1-9][0-9]{0,9}", args.revision)
            or not 15 <= args.timeout <= 1800):
        parser.error("invalid registration arguments")
    try:
        reconcile(KubernetesAPI(), InClusterAuthentik("/var/run/authentik/token"),
                  args.slug, args.origin, args.blueprint_sha256, args.release, args.namespace,
                  args.revision, args.timeout)
    except gateway.ReconciliationError as exc:
        print(f"reconciliation failed: {exc}")
        return 1
    print("Authentik registration verified and outpost reconciled")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
