import copy
import hashlib
import http.server
import importlib.util
import json
import os
import tempfile
import textwrap
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "authentik_gateway_test", ROOT / "helm/home-platform/files/authentik_gateway.py"
)
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)

FLOW1 = "11111111-1111-1111-1111-111111111111"
FLOW2 = "22222222-2222-2222-2222-222222222222"
APP = "33333333-3333-3333-3333-333333333333"
GROUP = "44444444-4444-4444-4444-444444444444"
CONTENT = "version: 1\nentries: []"
ORIGIN = "https://platform.tail1234.ts.net"


class FakeAPI:
    def __init__(self):
        self.blueprint = {
            "path": "custom/application-registered.yaml",
            "status": "successful",
            "enabled": True,
            "last_applied_hash": hashlib.sha512(CONTENT.encode()).hexdigest(),
        }
        self.app = {
            "pk": APP,
            "slug": "example",
            "provider": None,
            "meta_launch_url": ORIGIN + "/example/",
        }
        self.shared = {"slug": "platform-shared-gateway", "provider": 7}
        self.provider = {
            "pk": 7,
            "name": "platform-shared-forward-auth",
            "mode": "forward_single",
            "external_host": ORIGIN,
            "skip_path_regex": "",
            "authorization_flow": FLOW1,
            "invalidation_flow": FLOW2,
        }
        self.group = {"pk": GROUP, "name": "example-users", "is_superuser": False}
        self.bindings = [
            {
                "target": APP,
                "group": GROUP,
                "policy": None,
                "user": None,
                "enabled": True,
                "negate": False,
                "failure_result": False,
                "expiring": False,
                "order": 0,
            }
        ]
        self.outpost = {
            "pk": "outpost-uuid",
            "name": "authentik Embedded Outpost",
            "type": "proxy",
            "providers": [3, 5],
        }
        self.patch_calls = []

    def listing(self, endpoint, **filters):
        return {
            "providers/proxy/": [self.provider],
            "managed/blueprints/": [self.blueprint],
            "core/groups/": [self.group],
            "policies/bindings/": self.bindings,
            "outposts/instances/": [self.outpost],
        }[endpoint]

    def request(self, path, *, method="GET", body=None, missing_ok=False):
        if method == "PATCH":
            self.patch_calls.append(copy.deepcopy(body))
            self.outpost["providers"] = list(body["providers"])
            return self.outpost
        if path == "core/applications/platform-shared-gateway/":
            return self.shared
        if path.startswith("core/applications/"):
            return self.app
        if path.startswith("providers/proxy/"):
            return self.provider
        if path == "flows/instances/default-provider-authorization-implicit-consent/":
            return {
                "pk": FLOW1,
                "slug": "default-provider-authorization-implicit-consent",
            }
        if path == "flows/instances/default-provider-invalidation-flow/":
            return {"pk": FLOW2, "slug": "default-provider-invalidation-flow"}
        if path.startswith("outposts/instances/"):
            return self.outpost
        if path == "core/users/me/":
            return {
                "user": {
                    "type": "service_account",
                    "is_superuser": False,
                    "is_active": True,
                }
            }
        if path == "admin/version/":
            return {"version_current": "2026.8.5"}
        raise AssertionError(path)


class AuthentikGatewayTest(unittest.TestCase):
    def test_mobile_binding_verification(self):
        api = FakeAPI()
        callback = "lab.hehmde.mobile:/oauth2redirect/example"
        content = (
            "    attrs:\n      expression: |\n        return {}\n"
            "  - model: authentik_providers_oauth2.oauth2provider\n"
            f'      redirect_uris: [{{ matching_mode: strict, redirect_uri_type: authorization, url: "{callback}" }}]'
        )
        api.blueprint["last_applied_hash"] = hashlib.sha512(
            content.encode()
        ).hexdigest()
        with self.assertRaises(gateway.ReconciliationError):
            gateway.verify_import(api, "example", ORIGIN, content)
        request, listing = api.request, api.listing
        mobile = dict(
            pk="mobile",
            slug="example-mobile",
            provider=42,
            meta_launch_url="blank://blank",
            policy_engine_mode="all",
        )
        client = dict(
            pk=42,
            name="example-mobile",
            client_id="example-mobile",
            client_type="public",
            issuer_mode="per_provider",
            sub_mode="hashed_user_id",
            include_claims_in_id_token=True,
            signing_key=GROUP,
            authorization_flow=FLOW1,
            invalidation_flow=FLOW2,
            grant_types=["refresh_token", "authorization_code"],
            access_token_validity="minutes=5",
            refresh_token_validity="days=180",
            refresh_token_threshold="seconds=0",
            jwt_federation_sources=[],
            jwt_federation_providers=[],
            encryption_key=None,
            property_mappings=[APP, FLOW1, FLOW2],
            redirect_uris=[
                dict(
                    url=callback,
                    matching_mode="strict",
                    redirect_uri_type="authorization",
                )
            ],
        )
        policy = dict(
            pk=APP, name="platform-example-mobile-pkce", expression=gateway.PKCE_POLICY
        )
        flow = "default-provider-authorization-explicit-consent"
        custom = dict(
            pk=APP,
            name="platform-example-mobile",
            scope_name="example.mobile",
            expression="return {}",
        )
        endpoints = {
            "core/applications/example-mobile/": mobile,
            "providers/oauth2/42/": client,
            f"policies/expression/{APP}/": policy,
            f"flows/instances/{flow}/": dict(pk=FLOW1, slug=flow),
            f"crypto/certificatekeypairs/{GROUP}/": dict(
                pk=GROUP,
                name="authentik Self-signed Certificate",
                key_type="rsa",
                private_key_available=True,
            ),
            f"propertymappings/provider/scope/{APP}/": custom,
        }
        for pk, scope in ((FLOW1, "openid"), (FLOW2, "offline_access")):
            endpoints[f"propertymappings/provider/scope/{pk}/"] = dict(
                pk=pk,
                scope_name=scope,
                managed="goauthentik.io/providers/oauth2/scope-" + scope,
            )
        api.request = (
            lambda path, **kw: endpoints[path]
            if path in endpoints
            else request(path, **kw)
        )
        with self.assertRaises(gateway.ReconciliationError):
            gateway.verify_import(api, "example", ORIGIN, content)
        pkce = dict(api.bindings[0], target="mobile", order=1, policy=APP, group=None)
        api.listing = (
            lambda endpoint, **kw: [dict(api.bindings[0], target="mobile"), pkce]
            if kw.get("target") == "mobile"
            else listing(endpoint, **kw)
        )
        self.assertEqual(gateway.verify_import(api, "example", ORIGIN, content), 7)
        for target, changes in (
            (mobile, {"policy_engine_mode": "any"}),
            (policy, {"expression": "return True"}),
            (pkce, {"enabled": False}),
            (pkce, {"failure_result": True}),
            (client, {"client_id": "other-mobile"}),
            (client, {"access_token_validity": "minutes=15"}),
            (client, {"sub_mode": "user_email"}),
            (client, {"client_type": "confidential"}),
            (client, {"grant_types": ["implicit"]}),
            (client, {"refresh_token_threshold": "minutes=5"}),
            (client, {"issuer_mode": "global"}),
            (client, {"signing_key": None}),
            (client, {"property_mappings": [FLOW1, FLOW2]}),
            (
                client,
                {
                    "redirect_uris": client["redirect_uris"]
                    + [{"url": "https://other.example"}]
                },
            ),
            (
                client,
                {
                    "redirect_uris": [
                        dict(client["redirect_uris"][0], matching_mode="regex")
                    ]
                },
            ),
            (custom, {"expression": "return forged"}),
        ):
            with (
                self.subTest(changes=changes),
                patch.dict(target, changes),
                self.assertRaises(gateway.ReconciliationError),
            ):
                gateway.verify_import(api, "example", ORIGIN, content)

    def test_pkce_policy_requires_s256_and_a_challenge(self):
        # Exercise the exact expression enforced by the verifier and emitted by Helm.
        template = (ROOT / "helm/application/templates/_gateway.tpl").read_text()
        self.assertIn(textwrap.indent(gateway.PKCE_POLICY, "        "), template)
        namespace = {}
        exec(
            "def valid(request):\n" + textwrap.indent(gateway.PKCE_POLICY, "    "),
            namespace,
        )
        for method, challenge, expected in (
            ("S256", "a" * 43, True),
            ("S256", None, False),
            ("S256", "", False),
            ("plain", "a" * 43, False),
            (None, "a" * 43, False),
        ):
            context = {
                "oauth_code_challenge_method": method,
                "oauth_code_challenge": challenge,
            }
            self.assertIs(
                namespace["valid"](SimpleNamespace(context=context)), expected
            )

    def test_exact_import_and_policy_verification(self):
        api = FakeAPI()
        gateway.preflight(api)
        self.assertEqual(gateway.verify_import(api, "example", ORIGIN, CONTENT), 7)
        api.blueprint["last_applied_hash"] = "old"
        with self.assertRaises(gateway.PendingImport):
            gateway.verify_import(api, "example", ORIGIN, CONTENT)

    def test_api_only_requires_exact_api_launch_path(self):
        api = FakeAPI()
        with self.assertRaises(gateway.ReconciliationError):
            gateway.verify_import(
                api, "example", ORIGIN, CONTENT, api_only=True, launch_path="/api"
            )
        api.app["meta_launch_url"] = (
            ORIGIN
            + "/outpost.goauthentik.io/start?rd=https%3A%2F%2Fplatform.tail1234.ts.net%2Fexample%2Fapi"
        )
        self.assertEqual(
            gateway.verify_import(
                api, "example", ORIGIN, CONTENT, api_only=True, launch_path="/api"
            ),
            7,
        )
        with self.assertRaises(gateway.ReconciliationError):
            gateway.verify_import(api, "example", ORIGIN, CONTENT)

    def test_exact_custom_launch_path_during_import(self):
        api = FakeAPI()
        start = (
            ORIGIN
            + "/outpost.goauthentik.io/start?rd=https%3A%2F%2Fplatform.tail1234.ts.net%2Fexample%2F"
        )
        for api_only, path, launch_url in (
            (False, "/desk/Team-1_a", ORIGIN + "/example/desk/Team-1_a"),
            (True, "/", start.removesuffix("%2F")),
            (True, "/v2/reports", start + "v2%2Freports"),
        ):
            with self.subTest(path=path):
                api.app["meta_launch_url"] = launch_url
                self.assertEqual(
                    gateway.wait_for_import(
                        api,
                        "example",
                        ORIGIN,
                        CONTENT,
                        api_only=api_only,
                        launch_path=path,
                    ),
                    7,
                )
                with self.assertRaises(gateway.ReconciliationError):
                    gateway.verify_import(
                        api,
                        "example",
                        ORIGIN,
                        CONTENT,
                        api_only=api_only,
                        launch_path="/different",
                    )

    def test_public_base_path_does_not_change_identity(self):
        api = FakeAPI()
        api.app["meta_launch_url"] = ORIGIN + "/catalog/"
        self.assertEqual(
            gateway.verify_import(
                api, "example", ORIGIN, CONTENT, base_path="/catalog"
            ),
            7,
        )
        with self.assertRaises(gateway.ReconciliationError):
            gateway.verify_import(api, "example", ORIGIN, CONTENT)
        for base in ("", "/", "//elsewhere", "/parent/app", "/a?b", "/../a", "/A"):
            with (
                self.subTest(base=base),
                self.assertRaises(gateway.ReconciliationError),
            ):
                gateway.verify_import(api, "example", ORIGIN, CONTENT, base_path=base)

    def test_unsafe_launch_paths_are_rejected_even_if_they_match(self):
        api = FakeAPI()
        for path in (
            "",
            "desk",
            "//host",
            "/desk/",
            "/a//b",
            "/.",
            "/../other",
            "/%2e%2e",
            "/a%2fb",
            "/a?x",
            "/a#section",
            "/a\n",
            "/a\\b",
        ):
            with self.subTest(path=path):
                api.app["meta_launch_url"] = ORIGIN + "/example" + path
                with self.assertRaises(gateway.ReconciliationError):
                    gateway.verify_import(
                        api, "example", ORIGIN, CONTENT, launch_path=path
                    )

    def test_distinct_blueprint_and_origin(self):
        api = FakeAPI()
        with self.assertRaises(gateway.PendingImport):
            gateway.verify_import(api, "example", ORIGIN, CONTENT, "-1")
        api.blueprint["path"] = "custom/application-registered-1.yaml"
        self.assertEqual(
            gateway.verify_import(api, "example", ORIGIN, CONTENT, "-1"), 7
        )
        listing = api.listing
        api.listing = lambda endpoint, **kw: listing(endpoint, **kw) + (
            [{"pk": 8, "external_host": ORIGIN + "/"}]
            if endpoint == "providers/proxy/"
            else []
        )
        with self.assertRaises(gateway.ReconciliationError):
            gateway.verify_import(api, "example", ORIGIN, CONTENT, "-1")

    def test_rejects_bypass_and_ambiguous_policy(self):
        changes = [
            lambda x: x.group.update(name="staff|example-users"),
            lambda x: x.app.update(provider=7),
            lambda x: x.app.update(meta_launch_url=ORIGIN + "/another/"),
            lambda x: x.shared.update(provider=None),
            lambda x: x.provider.update(name="example-forward-auth"),
            lambda x: x.provider.update(skip_path_regex=".*"),
            lambda x: x.provider.update(mode="forward_domain"),
            lambda x: x.provider.update(external_host="https://wrong.ts.net"),
            lambda x: x.bindings[0].update(negate=True),
            lambda x: x.bindings[0].update(failure_result=True),
            lambda x: x.bindings.append({"enabled": True, "user": 1}),
            lambda x: x.group.update(is_superuser=True),
        ]
        for change in changes:
            api = FakeAPI()
            change(api)
            with self.assertRaises(gateway.ReconciliationError):
                gateway.verify_import(api, "example", ORIGIN, CONTENT)

    def test_additive_outpost_and_idempotency(self):
        api = FakeAPI()
        lock = SimpleNamespace(retain=False)
        gateway.reconcile_outpost(api, lock, 7)
        self.assertEqual(api.outpost["providers"], [3, 5, 7])
        self.assertEqual(api.patch_calls, [{"type": "proxy", "providers": [3, 5, 7]}])
        self.assertFalse(lock.retain)
        gateway.reconcile_outpost(api, lock, 7)
        self.assertEqual(len(api.patch_calls), 1)

    def test_uncertain_patch_retains_lock(self):
        api = FakeAPI()
        lock = SimpleNamespace(retain=False)

        def fail(*args, **kwargs):
            raise gateway.ReconciliationError("network failed")

        api.request = fail
        with self.assertRaises(gateway.ReconciliationError):
            gateway.reconcile_outpost(api, lock, 7)
        self.assertTrue(lock.retain)

    def test_competing_writers_and_conditional_release(self):
        state = {}
        calls = []

        def fake_run(command, *, parse_json=False, input_data=None):
            body = json.loads(input_data)
            calls.append((command, body))
            if "create" in command:
                if state:
                    raise RuntimeError("already exists")
                state.update(uid="uid-1", resourceVersion="9")
                return {"metadata": dict(state)}
            expected = body["preconditions"]
            if expected != state:
                raise RuntimeError("precondition failed")
            state.clear()
            return ""

        with gateway.OutpostLock(["kubectl"], fake_run):
            with self.assertRaises(gateway.ReconciliationError):
                with gateway.OutpostLock(["kubectl"], fake_run):
                    pass
        self.assertEqual(state, {})
        self.assertEqual(
            calls[-1][1]["preconditions"], {"uid": "uid-1", "resourceVersion": "9"}
        )

    def test_ambiguous_write_does_not_release_lock(self):
        calls = []

        def fake_run(command, *, parse_json=False, input_data=None):
            calls.append(command)
            return {"metadata": {"uid": "uid-1", "resourceVersion": "9"}}

        with self.assertRaises(gateway.ReconciliationError):
            with gateway.OutpostLock(["kubectl"], fake_run) as lock:
                lock.retain = True
                raise gateway.ReconciliationError("uncertain")
        self.assertEqual(len(calls), 1)

    def test_changed_lock_uid_or_version_is_not_unconditionally_deleted(self):
        calls = []

        def fake_run(command, *, parse_json=False, input_data=None):
            body = json.loads(input_data)
            calls.append((command, body))
            if "create" in command:
                return {"metadata": {"uid": "first-owner", "resourceVersion": "9"}}
            self.assertEqual(
                body["preconditions"], {"uid": "first-owner", "resourceVersion": "9"}
            )
            raise RuntimeError("server rejected mismatched preconditions")

        with self.assertRaises(gateway.ReconciliationError):
            with gateway.OutpostLock(["kubectl"], fake_run):
                pass
        self.assertEqual(len(calls), 2)

    def test_kubectl_raw_delete_sends_uid_and_version_preconditions(self):
        received = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_DELETE(self):
                if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                    chunks = []
                    while True:
                        size = int(self.rfile.readline().split(b";", 1)[0], 16)
                        if not size:
                            self.rfile.readline()
                            break
                        chunks.append(self.rfile.read(size))
                        self.rfile.read(2)
                    payload = b"".join(chunks)
                else:
                    payload = self.rfile.read(
                        int(self.headers.get("Content-Length", "0"))
                    )
                received.append(
                    (gateway.urllib.parse.urlsplit(self.path).path, json.loads(payload))
                )
                body = b'{"kind":"Status","apiVersion":"v1","status":"Success"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                kubeconfig = Path(tmp) / "config"
                kubeconfig.write_text(
                    json.dumps(
                        {
                            "apiVersion": "v1",
                            "kind": "Config",
                            "clusters": [
                                {
                                    "name": "fake",
                                    "cluster": {
                                        "server": f"http://127.0.0.1:{server.server_port}"
                                    },
                                }
                            ],
                            "contexts": [
                                {"name": "fake", "context": {"cluster": "fake"}}
                            ],
                            "current-context": "fake",
                        }
                    )
                )
                options = {
                    "apiVersion": "v1",
                    "kind": "DeleteOptions",
                    "preconditions": {"uid": "uid-1", "resourceVersion": "9"},
                }
                result = gateway.subprocess.run(
                    [
                        "kubectl",
                        "--kubeconfig",
                        str(kubeconfig),
                        "delete",
                        "--raw",
                        "/api/v1/namespaces/platform/configmaps/" + gateway.LOCK,
                        "-f",
                        "-",
                        "--request-timeout=20s",
                    ],
                    input=json.dumps(options),
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.assertEqual(
            received,
            [("/api/v1/namespaces/platform/configmaps/" + gateway.LOCK, options)],
        )

    def test_unexpected_outpost_after_patch_retains_lock(self):
        api = FakeAPI()
        lock = SimpleNamespace(retain=False)
        original = api.request

        def changed(path, **kwargs):
            response = original(path, **kwargs)
            if kwargs.get("method", "GET") == "GET" and path.startswith(
                "outposts/instances/"
            ):
                return {"type": "proxy", "providers": [7]}
            return response

        api.request = changed
        with self.assertRaises(gateway.ReconciliationError):
            gateway.reconcile_outpost(api, lock, 7)
        self.assertTrue(lock.retain)

    def test_scope_and_token_validation(self):
        api = FakeAPI()
        gateway.preflight(api)
        original = api.request

        def wrong(path, **kwargs):
            if path == "core/users/me/":
                return {
                    "user": {
                        "type": "internal",
                        "is_superuser": True,
                        "is_active": True,
                    }
                }
            return original(path, **kwargs)

        api.request = wrong
        with self.assertRaises(gateway.ReconciliationError):
            gateway.preflight(api)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "token"
            path.write_text("test-token\n")
            if os.name != "nt":
                path.chmod(0o600)
            self.assertEqual(gateway.read_token(path), "test-token")
            path.write_text("bad token")
            with self.assertRaises(gateway.ReconciliationError):
                gateway.read_token(path)

    def test_import_wait_is_bounded(self):
        api = FakeAPI()
        api.blueprint["status"] = "unknown"
        with self.assertRaises(gateway.ReconciliationError):
            gateway.wait_for_import(api, "example", ORIGIN, CONTENT, timeout=0)

    def test_port_forward_is_loopback_only_and_terminated(self):
        class Process:
            stdout = iter(["Forwarding from 127.0.0.1:43210 -> 9000\n"])
            stopped = False

            def poll(self):
                return None

            def terminate(self):
                self.stopped = True

            def wait(self, timeout):
                return 0

        process = Process()
        with patch.object(gateway.subprocess, "Popen", return_value=process) as popen:
            with gateway.port_forward(["kubectl", "--context", "test"], timeout=1) as (
                port,
                current,
            ):
                self.assertEqual(port, 43210)
                self.assertIs(current, process)
        command = popen.call_args.args[0]
        self.assertIn("127.0.0.1", command)
        self.assertNotIn("token", " ".join(command))
        self.assertTrue(process.stopped)

    def test_port_forward_failure_is_bounded_and_terminated(self):
        class Process:
            stdout = iter([])
            stopped = False

            def poll(self):
                return 1

            def terminate(self):
                self.stopped = True

            def wait(self, timeout):
                return 0

        process = Process()
        with patch.object(gateway.subprocess, "Popen", return_value=process):
            with self.assertRaises(gateway.ReconciliationError):
                with gateway.port_forward(["kubectl"], timeout=1):
                    pass
        self.assertTrue(process.stopped)


if __name__ == "__main__":
    unittest.main()
