import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helm/home-platform/files"))
import authentik_gateway as gateway

cluster = gateway


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.kube = Mock()
        self.kube.slot.return_value = ("blueprint", "uid", "123")
        self.kube.request.return_value = {
            "metadata": {"uid": "123", "resourceVersion": "456"}
        }
        self.digest = hashlib.sha256(b"blueprint").hexdigest()

    def test_numbered_slot_checks_owner_and_writes_separate_evidence(self):
        with patch.object(cluster.ssl, "create_default_context"):
            kube = cluster.KubernetesAPI(suffix="-2", owner=("example", "example"))
        kube.request = Mock(
            return_value={
                "metadata": {
                    "uid": "uid",
                    "resourceVersion": "1",
                    "annotations": {
                        "meta.helm.sh/release-name": "other",
                        "meta.helm.sh/release-namespace": "example",
                    },
                },
                "data": {"application.yaml": "blueprint"},
            }
        )
        with self.assertRaises(cluster.ReconciliationError):
            kube.slot()
        kube.request.return_value["metadata"]["annotations"][
            "meta.helm.sh/release-name"
        ] = "example"
        self.assertEqual(kube.slot(), ("blueprint", "uid", "1"))
        self.assertTrue(
            kube.request.call_args.args[0].endswith(
                "/platform-application-registration-2"
            )
        )
        kube.request.return_value["data"] = {"state": "pending"}
        kube.evidence({"state": "pending"})
        write = kube.request.call_args_list[-2].args
        self.assertEqual(write[1], "PUT")
        self.assertEqual(
            write[2]["metadata"]["name"], "platform-authentik-reconciler-evidence-2"
        )
        self.assertTrue(
            kube.request.call_args.args[0].endswith(
                "/platform-authentik-reconciler-evidence-2"
            )
        )

    def test_lock_release_has_identity_preconditions(self):
        with cluster.InClusterLock(self.kube):
            pass
        method, args = self.kube.request.call_args.args[1:]
        self.assertEqual(method, "DELETE")
        self.assertEqual(
            args["preconditions"], {"uid": "123", "resourceVersion": "456"}
        )

    def test_ambiguous_write_keeps_lock(self):
        with cluster.InClusterLock(self.kube) as lock:
            lock.retain = True
        self.assertEqual(self.kube.request.call_count, 1)

    def test_changed_registration_stops_before_identity_update(self):
        self.kube.slot.side_effect = [
            ("blueprint", "uid", "123"),
            ("changed", "uid", "124"),
        ]
        with (
            patch.object(gateway, "preflight"),
            patch.object(gateway, "wait_for_import"),
            patch.object(gateway, "reconcile_outpost") as write,
        ):
            with self.assertRaises(gateway.ReconciliationError):
                cluster.reconcile(
                    self.kube,
                    Mock(),
                    "gugum",
                    "https://a.ts.net",
                    self.digest,
                    "gugum",
                    "gugum",
                    "1",
                )
            write.assert_not_called()

    def test_success_checks_import_again_under_lock(self):
        api = Mock()
        api.listing.return_value = [
            {
                "name": "authentik Embedded Outpost",
                "pk": "01234567-89ab-cdef-0123-456789abcdef",
                "type": "proxy",
                "providers": [42],
            }
        ]
        with (
            patch.object(gateway, "preflight"),
            patch.object(cluster, "KubernetesAPI", return_value=self.kube),
            patch.object(cluster, "InClusterAuthentik", return_value=api),
            patch.object(gateway, "verify_import", return_value=42) as verify,
            patch.object(gateway, "reconcile_outpost") as write,
        ):
            result = cluster.main(
                self.registration_args()
                + ["--api-only", "--launch-path", "/v2/reports"]
            )
            self.assertEqual(result, 0)
            self.assertEqual(verify.call_count, 2)
            for call in verify.call_args_list:
                self.assertEqual(call.args[-3:], (True, "/v2/reports", "/reports"))
            self.assertEqual(write.call_args.args[2], 42)
            self.assertEqual(self.kube.slot.call_count, 3)
            self.assertEqual(
                [call.args[0]["state"] for call in self.kube.evidence.call_args_list],
                ["pending", "verified"],
            )
            self.assertEqual(self.kube.evidence.call_args.args[0]["provider-id"], "42")

    def test_unknown_hash_refuses_before_api(self):
        with patch.object(gateway, "preflight") as preflight:
            with self.assertRaises(gateway.ReconciliationError):
                cluster.reconcile(
                    self.kube,
                    Mock(),
                    "gugum",
                    "https://a.ts.net",
                    "0" * 64,
                    "gugum",
                    "gugum",
                    "1",
                )
            preflight.assert_not_called()

    def test_failed_verification_leaves_pending_evidence(self):
        with patch.object(
            gateway, "preflight", side_effect=gateway.ReconciliationError("denied")
        ):
            with self.assertRaises(gateway.ReconciliationError):
                cluster.reconcile(
                    self.kube,
                    Mock(),
                    "gugum",
                    "https://a.ts.net",
                    self.digest,
                    "gugum",
                    "gugum",
                    "2",
                )
        self.assertEqual(
            [call.args[0]["state"] for call in self.kube.evidence.call_args_list],
            ["pending"],
        )
        self.assertEqual(self.kube.evidence.call_args.args[0]["revision"], "2")

    def test_ambiguous_evidence_write_retains_lock(self):
        self.kube.evidence.side_effect = gateway.ReconciliationError("write uncertain")
        with self.assertRaises(gateway.ReconciliationError):
            cluster.reconcile(
                self.kube,
                Mock(),
                "gugum",
                "https://a.ts.net",
                self.digest,
                "gugum",
                "gugum",
                "2",
            )
        self.assertEqual(self.kube.request.call_count, 1)

    @unittest.skipIf(os.name == "nt", "Unix file modes are required")
    def test_projected_private_token_allows_symlink_and_rejects_world_read(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "secret"
            source.write_text("token", encoding="ascii")
            source.chmod(0o440)
            link = Path(directory) / "token"
            link.symlink_to(source)
            self.assertEqual(cluster.projected_token(link, private=True), "token")
            source.chmod(0o444)
            with self.assertRaises(gateway.ReconciliationError):
                cluster.projected_token(link, private=True)

    def registration_args(self, origin="https://a.ts.net"):
        return [
            "--slug",
            "gugum",
            "--base-path",
            "/reports",
            "--launch-path",
            "/",
            "--origin",
            origin,
            "--blueprint-sha256",
            self.digest,
            "--release",
            "gugum",
            "--namespace",
            "gugum",
            "--revision",
            "1",
        ]

    def test_invalid_registration_does_not_open_connections(self):
        with patch.object(cluster, "KubernetesAPI") as connect:
            for args in (
                self.registration_args("https://bad..ts.net"),
                self.registration_args() + ["--launch-path", "/../other"],
                self.registration_args() + ["--base-path", "/other/app"],
            ):
                with self.subTest(args=args), self.assertRaises(SystemExit):
                    cluster.main(args)
            connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
