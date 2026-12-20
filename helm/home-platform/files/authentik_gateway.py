import argparse
import ssl

"""Narrow Authentik 2026.8.5 registration verification and outpost reconciliation."""

import hashlib
import json
import os
import queue
import re
import stat
import subprocess
import threading
import textwrap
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
        process = subprocess.Popen(
            kubectl
            + [
                "-n",
                "platform",
                "port-forward",
                "--address",
                "127.0.0.1",
                "service/platform-authentik",
                ":9000",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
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
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect()
        )

    def request(self, path, *, method="GET", body=None, missing_ok=False):
        if self.process.poll() is not None:
            raise ReconciliationError("local Authentik connection closed")
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            self.base + path,
            data=data,
            method=method,
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )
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
            raise ReconciliationError(
                f"Authentik API request failed (HTTP {exc.code})"
            ) from None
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
            if (
                not isinstance(total, int)
                or not isinstance(count, int)
                or total > 100
                or total < 0
            ):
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
    if (
        identity.get("type") != "service_account"
        or identity.get("is_superuser") is not False
        or identity.get("is_active") is not True
    ):
        raise ReconciliationError(
            "Authentik token must belong to an active non-superuser service account"
        )
    if api.request("admin/version/").get("version_current") != "2026.8.5":
        raise ReconciliationError(
            "unsupported Authentik version; this reconciler requires 2026.8.5"
        )
    outpost = unique(
        api.listing("outposts/instances/", name__iexact="authentik Embedded Outpost"),
        "name",
        "authentik Embedded Outpost",
    )
    if outpost.get("type") != "proxy":
        raise ReconciliationError("the embedded Authentik outpost is not a proxy")


def unique(items, key, expected, *, missing_pending=False):
    matches = [
        item for item in items if isinstance(item, dict) and item.get(key) == expected
    ]
    if not matches and missing_pending:
        raise PendingImport()
    if len(matches) != 1:
        raise ReconciliationError("expected exactly one matching Authentik object")
    return matches[0]


def valid_base_path(path):
    return (
        isinstance(path, str)
        and len(path) <= 49
        and re.fullmatch(r"/[a-z0-9]+(?:-[a-z0-9]+)*", path) is not None
    )


def valid_launch_path(path):
    return (
        isinstance(path, str)
        and re.fullmatch(r"/(?:[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*)?", path) is not None
    )


def verify_import(
    api,
    slug,
    origin,
    content,
    suffix="",
    api_only=False,
    launch_path="/",
    base_path=None,
):
    """Validate the applied exact file and security-relevant resulting objects."""
    if base_path is None:
        base_path = "/" + slug
    if not valid_base_path(base_path) or not valid_launch_path(launch_path):
        raise ReconciliationError("invalid application launch path")
    digest = hashlib.sha512(content.encode("utf-8")).hexdigest()
    path = f"custom/application-registered{suffix}.yaml"
    blueprint = unique(
        api.listing("managed/blueprints/", path=path),
        "path",
        path,
        missing_pending=True,
    )
    if (
        blueprint.get("status") != "successful"
        or blueprint.get("enabled") is not True
        or blueprint.get("last_applied_hash") != digest
    ):
        raise PendingImport()
    app = api.request(
        "core/applications/" + urllib.parse.quote(slug, safe="") + "/", missing_ok=True
    )
    route = "" if api_only and launch_path == "/" else launch_path
    launch_url = f"{origin}{base_path}{route}"
    if api_only:
        destination = urllib.parse.quote(launch_url, safe="")
        launch_url = f"{origin}/outpost.goauthentik.io/start?rd={destination}"
    if (
        app.get("slug") != slug
        or app.get("provider") is not None
        or app.get("meta_launch_url") != launch_url
        or not isinstance(app.get("pk"), str)
    ):
        raise ReconciliationError(
            "application registration differs from the expected blueprint"
        )
    shared = api.request("core/applications/platform-shared-gateway/", missing_ok=True)
    if (
        shared.get("slug") != "platform-shared-gateway"
        or type(shared.get("provider")) is not int
    ):
        raise ReconciliationError("shared sign-in provider is missing or invalid")
    provider = api.request(f"providers/proxy/{shared['provider']}/", missing_ok=True)
    if (
        provider.get("pk") != shared["provider"]
        or provider.get("name") != "platform-shared-forward-auth"
        or provider.get("mode") != "forward_single"
        or provider.get("external_host") != origin
        or provider.get("skip_path_regex") != ""
    ):
        raise ReconciliationError(
            "proxy provider differs from the expected secure configuration"
        )
    for other in api.listing("providers/proxy/"):
        if other.get("pk") == shared["provider"]:
            continue
        host = urllib.parse.urlsplit(other.get("external_host") or "").hostname
        if host == urllib.parse.urlsplit(origin).hostname:
            raise ReconciliationError(
                "another proxy provider uses this application host"
            )
    for key, expected in (
        ("authorization_flow", "default-provider-authorization-implicit-consent"),
        ("invalidation_flow", "default-provider-invalidation-flow"),
    ):
        flow_id = provider.get(key)
        if not isinstance(flow_id, str) or not re.fullmatch(
            r"[0-9a-fA-F-]{36}", flow_id
        ):
            raise ReconciliationError("proxy provider flow is invalid")
        flow = api.request("flows/instances/" + expected + "/")
        if flow.get("slug") != expected or flow.get("pk") != flow_id:
            raise ReconciliationError("proxy provider uses an unexpected flow")
    groups = api.listing("core/groups/", include_users="false")
    if any("|" in item["name"] for item in groups):
        raise ReconciliationError(
            "group names cannot contain the outpost group separator"
        )
    group = unique(
        groups,
        "name",
        slug + "-users",
        missing_pending=True,
    )
    if not isinstance(group.get("pk"), str) or group.get("is_superuser") is not False:
        raise ReconciliationError("users group has an invalid identifier")
    verify_users_binding(api, app, group)
    if "model: authentik_providers_oauth2.oauth2provider" in content:
        mobile = api.request(f"core/applications/{slug}-mobile/", missing_ok=True)
        if (
            mobile.get("slug") != slug + "-mobile"
            or type(mobile.get("provider")) is not int
            or mobile["provider"] == shared["provider"]
            or mobile.get("meta_launch_url") != "blank://blank"
            or mobile.get("policy_engine_mode") != "all"
            or not isinstance(mobile.get("pk"), str)
            or mobile["pk"] == app["pk"]
        ):
            raise ReconciliationError("mobile application registration differs")
        verify_users_binding(api, mobile, group, mobile_slug=slug)
        verify_mobile_provider(api, mobile, slug, content)
    return shared["provider"]


PKCE_POLICY = (
    'challenge = request.context.get("oauth_code_challenge")\n'
    'return request.context.get("oauth_code_challenge_method") == "S256" and isinstance(challenge, str) and len(challenge.strip()) == 43'
)


def verify_users_binding(api, app, group, mobile_slug=None):
    bindings = api.listing("policies/bindings/", target=app["pk"])
    enabled = [
        item
        for item in bindings
        if isinstance(item, dict) and item.get("enabled") is True
    ]
    if not enabled:
        raise PendingImport()
    if mobile_slug is not None:
        if len(enabled) != 2:
            raise ReconciliationError(
                "mobile authorization requires membership and PKCE"
            )
        binding = unique(enabled, "order", 1)
        policy_id = binding.get("policy")
        if (
            binding.get("target") != app["pk"]
            or binding.get("group") is not None
            or binding.get("user") is not None
            or binding.get("negate") is not False
            or binding.get("failure_result") is not False
            or binding.get("expiring") is not False
            or not valid_identifier(policy_id)
        ):
            raise ReconciliationError("invalid mobile PKCE binding")
        policy = api.request(f"policies/expression/{policy_id}/")
        if (
            policy.get("pk") != policy_id
            or policy.get("name") != f"platform-{mobile_slug}-mobile-pkce"
            or policy.get("expression") != PKCE_POLICY
        ):
            raise ReconciliationError("mobile PKCE policy differs")
        enabled.remove(binding)
    if (
        len(enabled) != 1
        or enabled[0].get("target") != app["pk"]
        or enabled[0].get("group") != group["pk"]
        or enabled[0].get("policy") is not None
        or enabled[0].get("user") is not None
        or enabled[0].get("negate") is not False
        or enabled[0].get("order") != 0
        or enabled[0].get("failure_result") is not False
        or enabled[0].get("expiring") is not False
    ):
        raise ReconciliationError(
            "application policy bindings do not enforce the expected users group"
        )


def valid_identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9-]{36}", value) is not None


def verify_mobile_provider(api, mobile, slug, content):
    # Read the callback from the reviewed registration, never from the live provider.
    redirects = re.findall(
        r'url: "(lab\.hehmde\.mobile(?:\.debug)?:/oauth2redirect/[a-z0-9-]+)"', content
    )
    if len(redirects) != 1 or not redirects[0].endswith("/" + slug):
        raise ReconciliationError("expected one registered mobile callback")
    provider = api.request(f"providers/oauth2/{mobile['provider']}/")
    expected = {
        "pk": mobile["provider"],
        "name": mobile["slug"],
        "client_id": mobile["slug"],
        "client_type": "public",
        "issuer_mode": "per_provider",
        "sub_mode": "hashed_user_id",
        "redirect_uris": [
            {
                "matching_mode": "strict",
                "redirect_uri_type": "authorization",
                "url": redirects[0],
            }
        ],
        "access_token_validity": "minutes=5",
        "refresh_token_validity": "days=180",
        "refresh_token_threshold": "seconds=0",
        "jwt_federation_sources": [],
        "jwt_federation_providers": [],
        "encryption_key": None,
    }
    if (
        any(k not in provider or provider[k] != v for k, v in expected.items())
        or provider.get("include_claims_in_id_token") is not True
        or not isinstance(provider.get("grant_types"), list)
        or sorted(provider["grant_types"]) != ["authorization_code", "refresh_token"]
    ):
        raise ReconciliationError("mobile OAuth2 provider differs")
    for field, name in (
        ("authorization_flow", "default-provider-authorization-explicit-consent"),
        ("invalidation_flow", "default-provider-invalidation-flow"),
    ):
        flow = api.request(f"flows/instances/{name}/")
        if (
            not valid_identifier(flow.get("pk"))
            or flow.get("slug") != name
            or provider.get(field) != flow["pk"]
        ):
            raise ReconciliationError("mobile authorization flow differs")
    key_id = provider.get("signing_key")
    if not valid_identifier(key_id):
        raise ReconciliationError("mobile signing key required")
    certificate = api.request(f"crypto/certificatekeypairs/{key_id}/")
    if (
        certificate.get("pk") != key_id
        or certificate.get("name") != "authentik Self-signed Certificate"
        or certificate.get("key_type") != "rsa"
        or certificate.get("private_key_available") is not True
    ):
        raise ReconciliationError("mobile signing certificate differs")
    verify_mobile_scopes(api, provider.get("property_mappings"), slug, content)


def verify_mobile_scopes(api, mappings, slug, content):
    if not isinstance(mappings, list) or len(mappings) != 3:
        raise ReconciliationError("unexpected mobile scope count")
    scopes = []
    for identifier in mappings:
        if not valid_identifier(identifier):
            raise ReconciliationError("invalid mobile scope identifier")
        scope = api.request(f"propertymappings/provider/scope/{identifier}/")
        if scope.get("pk") != identifier:
            raise ReconciliationError("mobile scope identifier differs")
        scopes.append(scope)
    for name in ("openid", "offline_access"):
        scope = unique(scopes, "scope_name", name)
        if scope.get("managed") != "goauthentik.io/providers/oauth2/scope-" + name:
            raise ReconciliationError("unexpected mobile system scope")
    scope = unique(scopes, "scope_name", slug + ".mobile")
    expression = re.search(r"\n      expression: \|\n((?:        [^\n]+\n)+)", content)
    if (
        not expression
        or scope.get("name") != f"platform-{slug}-mobile"
        or (scope.get("expression") or "").strip()
        != textwrap.dedent(expression[1]).strip()
    ):
        raise ReconciliationError("mobile UID or membership mapping differs")


def wait_for_import(
    api,
    slug,
    origin,
    content,
    timeout=300,
    suffix="",
    api_only=False,
    launch_path="/",
    base_path=None,
):
    deadline = time.monotonic() + timeout
    while True:
        try:
            return verify_import(
                api, slug, origin, content, suffix, api_only, launch_path, base_path
            )
        except PendingImport:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ReconciliationError(
                    "timed out waiting for the exact blueprint import"
                ) from None
            time.sleep(min(3, remaining))


LOCK = "platform-authentik-outpost-writer-lock"


class OutpostLock:
    """No expiration/stealing: on crash, an operator must verify the writer stopped."""

    def __init__(self, kubectl, run):
        self.kubectl, self.run = kubectl, run
        self.uid = self.version = None
        self.retain = False

    def __enter__(self):
        body = {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": LOCK, "namespace": "platform"},
            "data": {"owner": str(uuid.uuid4())},
        }
        try:
            created = self.run(
                self.kubectl
                + [
                    "-n",
                    "platform",
                    "create",
                    "-f",
                    "-",
                    "-o",
                    "json",
                    "--request-timeout=20s",
                ],
                parse_json=True,
                input_data=json.dumps(body),
            )
        except Exception as exc:
            raise ReconciliationError(
                "outpost writer lock is unavailable; inspect existing lock and writer"
            ) from exc
        meta = created.get("metadata", {})
        self.uid, self.version = meta.get("uid"), meta.get("resourceVersion")
        if not self.uid or not self.version:
            raise ReconciliationError(
                "outpost writer lock has invalid identity; inspect it before retrying"
            )
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.retain:
            return False
        options = {
            "apiVersion": "v1",
            "kind": "DeleteOptions",
            "preconditions": {"uid": self.uid, "resourceVersion": self.version},
        }
        try:
            self.run(
                self.kubectl
                + [
                    "delete",
                    "--raw",
                    "/api/v1/namespaces/platform/configmaps/" + LOCK,
                    "-f",
                    "-",
                    "--request-timeout=20s",
                ],
                input_data=json.dumps(options),
            )
        except Exception as error:
            raise ReconciliationError(
                "cannot safely release outpost writer lock; inspect it before retrying"
            ) from error
        return False


def reconcile_outpost(api, lock, provider):
    outpost = unique(
        api.listing("outposts/instances/", name__iexact="authentik Embedded Outpost"),
        "name",
        "authentik Embedded Outpost",
    )
    old = outpost.get("providers")
    if (
        outpost.get("type") != "proxy"
        or not isinstance(outpost.get("pk"), str)
        or not isinstance(old, list)
        or any(type(x) is not int for x in old)
        or len(set(old)) != len(old)
    ):
        raise ReconciliationError("embedded outpost has an unexpected configuration")
    if provider in old:
        return
    requested = old + [provider]
    # An ambiguous PATCH result must retain the lock: the server might still apply it.
    lock.retain = True
    api.request(
        "outposts/instances/" + urllib.parse.quote(outpost["pk"], safe="") + "/",
        method="PATCH",
        body={"type": "proxy", "providers": requested},
    )
    observed = api.request(
        "outposts/instances/" + urllib.parse.quote(outpost["pk"], safe="") + "/"
    )
    if observed.get("type") != "proxy" or set(observed.get("providers", [])) != set(
        requested
    ):
        raise ReconciliationError(
            "outpost provider update could not be verified; writer lock retained"
        )
    lock.retain = False


NAMESPACE = "platform"
SLOT = "platform-application-registration"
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
        raise ReconciliationError("cannot read projected API token") from None


class KubernetesAPI:
    def __init__(
        self,
        token_path=SA_DIR / "token",
        ca_path=SA_DIR / "ca.crt",
        *,
        suffix="",
        owner=None,
    ):
        self.suffix = suffix
        self.owner = owner
        self.token_path = token_path
        try:
            context = ssl.create_default_context(cafile=str(ca_path))
        except (OSError, ssl.SSLError):
            raise ReconciliationError("cannot load Kubernetes API CA") from None
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            NoRedirect(),
            urllib.request.HTTPSHandler(context=context),
        )

    def request(self, path, method="GET", body=None, *, missing_ok=False):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            KUBE_BASE + path,
            data=data,
            method=method,
            headers={
                "Authorization": "Bearer " + projected_token(self.token_path),
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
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
            raise ReconciliationError(
                f"Kubernetes API request failed (HTTP {exc.code})"
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise ReconciliationError("Kubernetes API request failed") from None

    def slot(self):
        obj = self.request(
            f"/api/v1/namespaces/{NAMESPACE}/configmaps/{SLOT}{self.suffix}"
        )
        data = obj.get("data", {})
        content = data.get("application.yaml") if isinstance(data, dict) else None
        if not isinstance(content, str) or not content:
            raise ReconciliationError("registration slot has no blueprint")
        metadata = obj.get("metadata", {})
        annotations = metadata.get("annotations", {})
        if self.owner != (
            annotations.get("meta.helm.sh/release-name"),
            annotations.get("meta.helm.sh/release-namespace"),
        ):
            raise ReconciliationError("registration owner does not match this release")
        if not metadata.get("uid") or not metadata.get("resourceVersion"):
            raise ReconciliationError("registration slot lacks Kubernetes identity")
        return content, metadata["uid"], metadata["resourceVersion"]

    def evidence(self, data):
        path = f"/api/v1/namespaces/{NAMESPACE}/configmaps/{EVIDENCE}{self.suffix}"
        old = self.request(path, missing_ok=True)
        metadata = {"name": EVIDENCE + self.suffix, "namespace": NAMESPACE}
        if old is not None:
            version = old.get("metadata", {}).get("resourceVersion")
            if not version:
                raise ReconciliationError(
                    "verification evidence lacks Kubernetes identity"
                )
            metadata["resourceVersion"] = version
        body = {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": metadata,
            "data": data,
        }
        self.request(
            path if old is not None else f"/api/v1/namespaces/{NAMESPACE}/configmaps",
            "PUT" if old is not None else "POST",
            body,
        )
        observed = self.request(path)
        if observed.get("data") != data:
            raise ReconciliationError("verification evidence could not be confirmed")


class InClusterLock:
    def __init__(self, kube):
        self.kube, self.retain = kube, False
        self.uid = self.version = None

    def __enter__(self):
        obj = self.kube.request(
            f"/api/v1/namespaces/{NAMESPACE}/configmaps",
            "POST",
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": LOCK, "namespace": NAMESPACE},
                "data": {"owner": str(uuid.uuid4())},
            },
        )
        meta = obj.get("metadata", {})
        self.uid, self.version = meta.get("uid"), meta.get("resourceVersion")
        if not self.uid or not self.version:
            raise ReconciliationError(
                "outpost lock has invalid identity; inspect it before retrying"
            )
        return self

    def __exit__(self, exc_type, exc, tb):
        if not self.retain:
            options = {
                "apiVersion": "v1",
                "kind": "DeleteOptions",
                "preconditions": {"uid": self.uid, "resourceVersion": self.version},
            }
            self.kube.request(
                f"/api/v1/namespaces/{NAMESPACE}/configmaps/{LOCK}", "DELETE", options
            )
        return False


class InClusterAuthentik(API):
    def __init__(self, token_path):
        self.base = AUTH_BASE
        self.token = projected_token(token_path, private=True)
        self.process = _Running()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect()
        )


class _Running:
    def poll(self):
        return None


def reconcile(
    kube,
    api,
    slug,
    origin,
    expected_sha256,
    release,
    namespace,
    revision,
    timeout=300,
    suffix="",
    api_only=False,
    launch_path="/",
    base_path=None,
):
    """Verify the live slot and Authentik state, then reconcile the shared outpost."""

    def expected_slot():
        content, uid, version = kube.slot()
        if hashlib.sha256(content.encode("utf-8")).hexdigest() != expected_sha256:
            raise ReconciliationError(
                "registration does not match the expected blueprint"
            )
        return content, uid, version

    content, uid, version = expected_slot()
    try:
        runner_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    except OSError:
        raise ReconciliationError("cannot verify reconciler executable files") from None
    evidence = {
        "state": "pending",
        "sha256": expected_sha256,
        "slug": slug,
        "origin": origin,
        "slot-uid": uid,
        "slot-resource-version": version,
        "release": release,
        "namespace": namespace,
        "revision": revision,
        "code-sha256": runner_hash,
        "provider-id": "",
        "outpost-id": "",
    }
    with InClusterLock(kube) as lock:
        lock.retain = True
        kube.evidence(evidence)
        lock.retain = False
        if expected_slot() != (content, uid, version):
            raise ReconciliationError("registration changed during reconciliation")
        preflight(api)
        wait_for_import(
            api,
            slug,
            origin,
            content,
            timeout,
            suffix,
            api_only,
            launch_path,
            base_path,
        )
        provider = verify_import(
            api, slug, origin, content, suffix, api_only, launch_path, base_path
        )
        reconcile_outpost(api, lock, provider)
        outpost = unique(
            api.listing(
                "outposts/instances/", name__iexact="authentik Embedded Outpost"
            ),
            "name",
            "authentik Embedded Outpost",
        )
        if (
            outpost.get("type") != "proxy"
            or not isinstance(outpost.get("pk"), str)
            or not re.fullmatch(r"[0-9a-fA-F-]{36}", outpost["pk"])
            or not isinstance(outpost.get("providers"), list)
            or type(provider) is not int
            or provider <= 0
            or provider not in outpost["providers"]
        ):
            raise ReconciliationError("outpost assignment could not be verified")
        if expected_slot() != (content, uid, version):
            raise ReconciliationError("registration changed during reconciliation")
        lock.retain = True
        kube.evidence(
            {
                **evidence,
                "state": "verified",
                "provider-id": str(provider),
                "outpost-id": outpost["pk"].lower(),
            }
        )
        lock.retain = False


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Verify and reconcile an Authentik application registration"
    )
    parser.add_argument("--api-only", action="store_true")
    parser.add_argument("--base-path", required=True)
    parser.add_argument("--launch-path", required=True)
    parser.add_argument("--slot-index", type=int, default=0)
    parser.add_argument("--slug", required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--blueprint-sha256", required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args(argv)
    if (
        not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.slug)
        or len(args.slug) > 48
        or not valid_base_path(args.base_path)
        or not valid_launch_path(args.launch_path)
        or not re.fullmatch(
            r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+ts\.net", args.origin
        )
        or not re.fullmatch(r"[a-f0-9]{64}", args.blueprint_sha256)
        or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,51}[a-z0-9])?", args.release)
        or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", args.namespace)
        or not re.fullmatch(r"[1-9][0-9]{0,9}", args.revision)
        or not 0 <= args.slot_index < 999
        or not 15 <= args.timeout <= 1800
    ):
        parser.error("invalid registration arguments")
    try:
        suffix = f"-{args.slot_index}" if args.slot_index else ""
        kube = KubernetesAPI(suffix=suffix, owner=(args.release, args.namespace))
        reconcile(
            kube,
            InClusterAuthentik("/var/run/authentik/token"),
            args.slug,
            args.origin,
            args.blueprint_sha256,
            args.release,
            args.namespace,
            args.revision,
            args.timeout,
            suffix,
            args.api_only,
            args.launch_path,
            args.base_path,
        )
    except ReconciliationError as exc:
        print(f"reconciliation failed: {exc}")
        return 1
    print("Authentik registration verified and outpost reconciled")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
