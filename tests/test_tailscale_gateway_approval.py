"""Security and idempotence checks for gateway host approval."""

import importlib.util
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "gateway_approval",
    Path(__file__).resolve().parents[1]
    / "scripts/tailscale/tailscale-approve-gateway.py",
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class GatewayApprovalTests(unittest.TestCase):
    def resources(self):
        return [
            {
                "metadata": {
                    "annotations": {
                        "meta.helm.sh/release-name": "home-platform",
                        "meta.helm.sh/release-namespace": "platform",
                        "tailscale.com/proxy-group": "platform-gateway",
                    }
                },
                "spec": {
                    "ingressClassName": "tailscale",
                    "tls": [{"hosts": ["gateway"]}],
                },
            },
            {
                "metadata": {
                    "annotations": {
                        "meta.helm.sh/release-name": "home-platform",
                        "meta.helm.sh/release-namespace": "platform",
                    }
                },
                "spec": {"type": "ingress", "proxyClass": "platform-gateway-isolated"},
                "status": {
                    "conditions": [{"type": "ProxyGroupReady", "status": "True"}],
                    "devices": [{"hostname": "gateway-0-1"}],
                },
            },
            {"metadata": {"uid": "statefulset-uid"}},
            {
                "metadata": {
                    "ownerReferences": [
                        {
                            "kind": "StatefulSet",
                            "uid": "statefulset-uid",
                            "controller": True,
                        }
                    ]
                },
                "status": {"conditions": [{"type": "Ready", "status": "True"}]},
            },
            {"Self": {"ID": "node-one", "DNSName": "gateway-0-1.sample.ts.net."}},
        ]

    def test_only_owned_ready_proxy_and_matching_service_are_trusted(self):
        resources = self.resources()
        with patch.object(module, "kubectl", side_effect=resources):
            self.assertEqual(module.current_host("gateway"), "node-one")
        for change in ("ingress", "pod", "identity"):
            resources = self.resources()
            if change == "ingress":
                resources[0]["spec"]["tls"][0]["hosts"] = ["other"]
            if change == "pod":
                resources[3]["metadata"]["ownerReferences"][0]["uid"] = "other"
            if change == "identity":
                resources[4]["Self"]["DNSName"] = "other.sample.ts.net."
            with (
                self.subTest(change=change),
                patch.object(module, "kubectl", side_effect=resources),
            ):
                with self.assertRaises(ValueError):
                    module.current_host("gateway")

    def test_unmanaged_or_unisolated_group_never_reaches_approval(self):
        for field in ("metadata", "type", "proxyClass"):
            resources = self.resources()
            group = resources[1]
            if field == "metadata":
                del group[field]
            else:
                group["spec"][field] = "other"
            with (
                self.subTest(field=field),
                patch.object(
                    module.sys, "argv", ["setup", "https://gateway.sample.ts.net"]
                ),
                patch.object(module, "kubectl", side_effect=resources),
                patch.object(module, "operator_token") as token,
                patch.object(module, "approve") as approve,
            ):
                with self.assertRaises(ValueError):
                    module.main()
                token.assert_not_called()
                approve.assert_not_called()

    def test_invalid_configuration_never_reaches_approval(self):
        for state in ("config-validation-failed", {"config-valid": False}):
            hosts = {"hosts": [{"nodeId": "node-one", "configured": state}]}
            with (
                self.subTest(state=state),
                patch.object(module, "request_json", return_value=hosts) as api,
            ):
                with self.assertRaises(module.PendingHost):
                    module.approve("gateway", "node-one", "token", attempts=1)
                self.assertEqual(api.call_count, 1)

    def test_approve_only_matching_host_and_verify(self):
        calls = []

        def api(url, token, data=None):
            calls.append((url, data))
            if url.endswith("/devices"):
                return {
                    "hosts": [
                        {"nodeId": "other", "configured": "config-valid"},
                        {"nodeId": "node-one", "configured": "config-valid"},
                    ]
                }
            return {
                "approved": len([c for c in calls if c[1]]) > 0,
                "autoApproved": False,
            }

        with (
            patch.object(module, "request_json", side_effect=api),
            patch.object(module, "current_host", return_value="node-one"),
        ):
            module.approve("gateway", "node-one", "test-token")
        self.assertEqual([data for _, data in calls if data], [{"approved": True}])
        self.assertTrue(all("/device/other/" not in url for url, _ in calls))

    def test_existing_manual_and_auto_approval_do_not_write(self):
        for state in (
            {"approved": True, "autoApproved": False},
            {"approved": False, "autoApproved": True},
        ):
            calls = []

            def api(url, token, data=None):
                calls.append(data)
                return (
                    {"hosts": [{"nodeId": "node-one", "configured": "ready"}]}
                    if url.endswith("/devices")
                    else state
                )

            with (
                self.subTest(state=state),
                patch.object(module, "request_json", side_effect=api),
                patch.object(module, "current_host", return_value="node-one"),
            ):
                module.approve("gateway", "node-one", "test-token")
            self.assertTrue(all(data is None for data in calls))

    def test_changed_proxy_and_duplicate_identity_fail_without_write(self):
        hosts = {"hosts": [{"nodeId": "node-one", "configured": "config-valid"}]}
        before = {"approved": False, "autoApproved": False}
        with (
            patch.object(module, "request_json", side_effect=[hosts, before]) as api,
            patch.object(module, "current_host", return_value="node-two"),
        ):
            with self.assertRaises(ValueError):
                module.approve("gateway", "node-one", "token")
            self.assertEqual(api.call_count, 2)
        with patch.object(
            module, "request_json", return_value={"hosts": hosts["hosts"] * 2}
        ) as api:
            with self.assertRaises(ValueError):
                module.approve("gateway", "node-one", "token")
            self.assertEqual(api.call_count, 1)

    def test_waits_for_registration_and_fails_closed(self):
        absent = urllib.error.HTTPError(
            "https://example.invalid", 404, "not found", None, None
        )
        ready = {"hosts": [{"nodeId": "node-one", "configured": "config-valid"}]}
        state = {"approved": True, "autoApproved": False}
        with (
            patch.object(
                module,
                "request_json",
                side_effect=[absent, {"hosts": []}, ready, state, state],
            ),
            patch.object(module, "current_host", return_value="node-one"),
            patch.object(module.time, "sleep") as sleep,
        ):
            module.approve("gateway", "node-one", "token", attempts=3)
        self.assertEqual(sleep.call_count, 2)
        with (
            patch.object(module, "request_json", return_value={"hosts": []}),
            patch.object(module.time, "sleep"),
        ):
            with self.assertRaises(module.PendingHost):
                module.approve("gateway", "node-one", "token", attempts=2)

    def test_existing_approval_rechecks_proxy_identity_without_write(self):
        hosts = {"hosts": [{"nodeId": "node-one", "configured": "ready"}]}
        state = {"approved": True, "autoApproved": False}
        with (
            patch.object(
                module, "request_json", side_effect=[hosts, state, state]
            ) as api,
            patch.object(module, "current_host", return_value="node-two"),
        ):
            with self.assertRaises(ValueError):
                module.approve("gateway", "node-one", "token")
            self.assertTrue(all(call.args[2:] == () for call in api.call_args_list))

    def test_operator_token_requests_only_required_scopes(self):
        import base64
        import io
        import json
        import urllib.parse

        secret = {
            "data": {
                key: base64.b64encode(b"fixture").decode()
                for key in ("client_id", "client_secret")
            }
        }
        with (
            patch.object(module, "kubectl", return_value=secret),
            patch.object(
                module.urllib.request,
                "urlopen",
                return_value=io.BytesIO(json.dumps({"access_token": "fake"}).encode()),
            ) as urlopen,
        ):
            self.assertEqual(module.operator_token(), "fake")
        fields = urllib.parse.parse_qs(urlopen.call_args.args[0].data.decode())
        self.assertEqual(fields["scope"], ["services devices:core"])
        self.assertEqual(fields["tags"], ["tag:k8s-operator"])
        self.assertNotIn("auth_keys", fields["scope"][0])

    def test_invalid_origin_is_rejected(self):
        for origin in (
            "https://other.example.com",
            "https://x.sample.ts.net/path",
            "https://x.sample.ts.net:443",
        ):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                module.service_name(origin)
        self.assertEqual(
            module.service_name("https://gateway.sample.ts.net"), "gateway"
        )


if __name__ == "__main__":
    unittest.main()
