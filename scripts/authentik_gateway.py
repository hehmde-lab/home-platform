"""Narrow Authentik 2026.8.5 registration verification and outpost reconciliation."""

import hashlib
import json
import os
import queue
import re
import stat
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path


class ReconciliationError(Exception):
    pass


class PendingImport(Exception):
    pass


def read_token(path):
    try:
        source = Path(path)
        info = source.lstat()
        if not stat.S_ISREG(info.st_mode) or (os.name != "nt" and info.st_mode & 0o077):
            raise ReconciliationError("API token file must be a private regular file")
        if info.st_size > 4096:
            raise ReconciliationError("API token file is invalid")
        token = source.read_text(encoding="ascii").rstrip("\r\n")
    except (OSError, UnicodeError) as exc:
        raise ReconciliationError("cannot read API token file") from exc
    if not token or not re.fullmatch(r"[\x21-\x7e]+", token):
        raise ReconciliationError("API token file is invalid")
    return token


@contextmanager
def port_forward(kubectl, timeout=30):
    """Let kubectl bind a random loopback port; never expose its output or credentials."""
    try:
        process = subprocess.Popen(kubectl + ["-n", "platform", "port-forward", "--address", "127.0.0.1",
                                             "service/platform-authentik", ":9000"],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ReconciliationError("cannot start local Authentik connection") from exc
    lines = queue.Queue()
    def drain():
        for line in process.stdout:
            lines.put(line)
        lines.put(None)
    thread = threading.Thread(target=drain, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + timeout
        port = None
        while time.monotonic() < deadline:
            try:
                line = lines.get(timeout=min(1, max(0.01, deadline - time.monotonic())))
            except queue.Empty:
                if process.poll() is not None:
                    break
                continue
            if line is None:
                break
            match = re.fullmatch(r"Forwarding from 127\.0\.0\.1:(\d+) -> 9000\s*", line)
            if match and 1 <= int(match.group(1)) <= 65535:
                port = int(match.group(1))
                break
        if port is None or process.poll() is not None:
            raise ReconciliationError("local Authentik connection did not become ready")
        yield port, process
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ReconciliationError("unexpected Authentik API redirect")


class API:
    def __init__(self, port, process, token):
        self.base = f"http://127.0.0.1:{port}/api/v3/"
        self.process, self.token = process, token
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(self, path, *, method="GET", body=None, missing_ok=False):
        if self.process.poll() is not None:
            raise ReconciliationError("local Authentik connection closed")
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={"Authorization": "Bearer " + self.token,
                                                  "Accept": "application/json", "Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=20) as response:
                data = response.read(2_000_001)
                if len(data) > 2_000_000:
                    raise ReconciliationError("Authentik API response is too large")
                result = json.loads(data)
                if not isinstance(result, dict):
                    raise ReconciliationError("Authentik API returned invalid JSON")
                return result
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and missing_ok:
                raise PendingImport() from None
            raise ReconciliationError(f"Authentik API request failed (HTTP {exc.code})") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise ReconciliationError("Authentik API request failed") from exc

    def listing(self, endpoint, **filters):
        result = []
        expected_count = None
        for page in range(1, 101):
            query = urllib.parse.urlencode({**filters, "page": page, "page_size": 100})
            obj = self.request(endpoint + "?" + query)
            pagination, entries = obj.get("pagination"), obj.get("results")
            if not isinstance(pagination, dict) or not isinstance(entries, list):
                raise ReconciliationError("Authentik API returned an invalid list")
            total, count = pagination.get("total_pages"), pagination.get("count")
            if not isinstance(total, int) or not isinstance(count, int) or total > 100 or total < 0:
                raise ReconciliationError("Authentik API returned invalid pagination")
            if expected_count is not None and count != expected_count:
                raise ReconciliationError("Authentik data changed during listing")
            expected_count = count
            result.extend(entries)
            if page >= max(total, 1):
                if len(result) != count:
                    raise ReconciliationError("Authentik listing is incomplete")
                return result
        raise ReconciliationError("Authentik listing is too large")


def preflight(api):
    identity = api.request("core/users/me/").get("user", {})
    if identity.get("type") != "service_account" or identity.get("is_superuser") is not False or identity.get("is_active") is not True:
        raise ReconciliationError("Authentik token must belong to an active non-superuser service account")
    if api.request("admin/version/").get("version_current") != "2026.8.5":
        raise ReconciliationError("unsupported Authentik version; this reconciler requires 2026.8.5")
    outpost = unique(api.listing("outposts/instances/", name__iexact="authentik Embedded Outpost"),
                     "name", "authentik Embedded Outpost")
    if outpost.get("type") != "proxy":
        raise ReconciliationError("the embedded Authentik outpost is not a proxy")


def unique(items, key, expected, *, missing_pending=False):
    matches = [item for item in items if isinstance(item, dict) and item.get(key) == expected]
    if not matches and missing_pending:
        raise PendingImport()
    if len(matches) != 1:
        raise ReconciliationError("expected exactly one matching Authentik object")
    return matches[0]


def verify_import(api, slug, origin, content):
    """Validate the applied exact file and security-relevant resulting objects."""
    digest = hashlib.sha512(content.encode("utf-8")).hexdigest()
    blueprint = unique(api.listing("managed/blueprints/", path="custom/application-registered.yaml"),
                       "path", "custom/application-registered.yaml", missing_pending=True)
    if blueprint.get("status") != "successful" or blueprint.get("enabled") is not True or blueprint.get("last_applied_hash") != digest:
        raise PendingImport()
    app = api.request("core/applications/" + urllib.parse.quote(slug, safe="") + "/", missing_ok=True)
    if app.get("slug") != slug or type(app.get("provider")) is not int or not isinstance(app.get("pk"), str):
        raise ReconciliationError("application registration differs from the expected blueprint")
    provider = api.request(f"providers/proxy/{app['provider']}/", missing_ok=True)
    if (provider.get("pk") != app["provider"] or provider.get("name") != slug + "-forward-auth"
            or provider.get("mode") != "forward_single" or provider.get("external_host") != origin
            or provider.get("skip_path_regex") != ""):
        raise ReconciliationError("proxy provider differs from the expected secure configuration")
    for key, expected in (("authorization_flow", "default-provider-authorization-implicit-consent"),
                          ("invalidation_flow", "default-provider-invalidation-flow")):
        flow_id = provider.get(key)
        if not isinstance(flow_id, str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", flow_id):
            raise ReconciliationError("proxy provider flow is invalid")
        flow = api.request("flows/instances/" + expected + "/")
        if flow.get("slug") != expected or flow.get("pk") != flow_id:
            raise ReconciliationError("proxy provider uses an unexpected flow")
    group = unique(api.listing("core/groups/", name=slug + "-users", include_users="false"),
                   "name", slug + "-users", missing_pending=True)
    if not isinstance(group.get("pk"), str) or group.get("is_superuser") is not False:
        raise ReconciliationError("users group has an invalid identifier")
    bindings = api.listing("policies/bindings/", target=app["pk"])
    enabled = [item for item in bindings if isinstance(item, dict) and item.get("enabled") is True]
    if not enabled:
        raise PendingImport()
    if (len(enabled) != 1 or enabled[0].get("target") != app["pk"] or enabled[0].get("group") != group["pk"]
            or enabled[0].get("policy") is not None or enabled[0].get("user") is not None
            or enabled[0].get("negate") is not False or enabled[0].get("order") != 0
            or enabled[0].get("failure_result") is not False or enabled[0].get("expiring") is not False):
        raise ReconciliationError("application policy bindings do not enforce the expected users group")
    return app["provider"]


def wait_for_import(api, slug, origin, content, timeout=300):
    deadline = time.monotonic() + timeout
    while True:
        try:
            return verify_import(api, slug, origin, content)
        except PendingImport:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ReconciliationError("timed out waiting for the exact blueprint import") from None
            time.sleep(min(3, remaining))


LOCK = "platform-authentik-outpost-writer-lock"


class OutpostLock:
    """No expiration/stealing: on crash, an operator must verify the writer stopped."""
    def __init__(self, kubectl, run):
        self.kubectl, self.run = kubectl, run
        self.uid = self.version = None
        self.retain = False

    def __enter__(self):
        body = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": LOCK, "namespace": "platform"},
                "data": {"owner": str(uuid.uuid4())}}
        try:
            created = self.run(self.kubectl + ["-n", "platform", "create", "-f", "-", "-o", "json", "--request-timeout=20s"],
                               parse_json=True, input_data=json.dumps(body))
        except Exception as exc:
            raise ReconciliationError("outpost writer lock is unavailable; inspect existing lock and writer") from exc
        meta = created.get("metadata", {})
        self.uid, self.version = meta.get("uid"), meta.get("resourceVersion")
        if not self.uid or not self.version:
            raise ReconciliationError("outpost writer lock has invalid identity; inspect it before retrying")
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.retain:
            return False
        options = {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": self.uid, "resourceVersion": self.version}}
        try:
            self.run(self.kubectl + ["delete", "--raw", "/api/v1/namespaces/platform/configmaps/" + LOCK,
                                     "-f", "-", "--request-timeout=20s"], input_data=json.dumps(options))
        except Exception as error:
            raise ReconciliationError("cannot safely release outpost writer lock; inspect it before retrying") from error
        return False


def reconcile_outpost(api, lock, provider):
    outpost = unique(api.listing("outposts/instances/", name__iexact="authentik Embedded Outpost"),
                     "name", "authentik Embedded Outpost")
    old = outpost.get("providers")
    if outpost.get("type") != "proxy" or not isinstance(outpost.get("pk"), str) or not isinstance(old, list) or any(type(x) is not int for x in old) or len(set(old)) != len(old):
        raise ReconciliationError("embedded outpost has an unexpected configuration")
    if provider in old:
        return
    requested = old + [provider]
    # An ambiguous PATCH result must retain the lock: the server might still apply it.
    lock.retain = True
    api.request("outposts/instances/" + urllib.parse.quote(outpost["pk"], safe="") + "/",
                method="PATCH", body={"type": "proxy", "providers": requested})
    observed = api.request("outposts/instances/" + urllib.parse.quote(outpost["pk"], safe="") + "/")
    if observed.get("type") != "proxy" or set(observed.get("providers", [])) != set(requested):
        raise ReconciliationError("outpost provider update could not be verified; writer lock retained")
    lock.retain = False
