import runpy
import unittest
from pathlib import Path


checks = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts/release/platform-release.py")
)
atlas_patch = checks["atlas_patch"]
managed_image = checks["managed_image"]
failed_image = checks["failed_image"]
recovery_revision = checks["recovery_revision"]
verify_release = checks["verify_release"]

IMAGE = "ghcr.io/hehmde-lab/home-platform/atlas@sha256:" + "a" * 64
LATEST = "ghcr.io/hehmde-lab/home-platform/atlas:latest"
SOURCE = "b" * 40
CONFLICT = (
    'Upgrade "home-platform" failed: conflict occurred while applying object '
    "platform/platform-atlas apps/v1, Kind=Deployment: Apply failed with 1 conflict: "
    'conflict with "helm" using apps/v1: .spec.template.spec.containers[name="atlas"].image'
)


def claim(operation, manager="helm", container="atlas"):
    fields = {f'k:{{"name":"{container}"}}': {"f:image": {}, "f:name": {}}}
    return {
        "manager": manager,
        "operation": operation,
        "apiVersion": "apps/v1",
        "fieldsType": "FieldsV1",
        "fieldsV1": {"f:spec": {"f:template": {"f:spec": {"f:containers": fields}}}},
    }


def deployment(*owners):
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "platform-atlas",
            "namespace": "platform",
            "uid": "8b3c684a-6b07-42c8-817a-0594ca5306da",
            "resourceVersion": "1024",
            "labels": {"app.kubernetes.io/managed-by": "Helm"},
            "annotations": {
                "meta.helm.sh/release-name": "home-platform",
                "meta.helm.sh/release-namespace": "platform",
            },
            "managedFields": list(owners),
        },
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {"name": "proxy", "image": "unrelated"},
                        {"name": "atlas", "image": IMAGE},
                    ]
                }
            }
        },
    }


class AtlasImageRecoveryTest(unittest.TestCase):
    def test_remove_only_the_helm_update_image_claim(self):
        live = deployment(
            claim("Update", "another-controller", "proxy"),
            claim("Update"),
            claim("Apply"),
        )
        patch = atlas_patch(live, IMAGE)
        self.assertEqual(
            patch[-1],
            {
                "op": "remove",
                "path": "/metadata/managedFields/1/fieldsV1/f:spec/f:template/f:spec/"
                'f:containers/k:{"name":"atlas"}/f:image',
            },
        )
        self.assertTrue(all(op["op"] == "test" for op in patch[:-1]))
        guards = {op["path"]: op["value"] for op in patch[:-1]}
        self.assertEqual(guards["/metadata/uid"], live["metadata"]["uid"])
        self.assertEqual(guards["/metadata/resourceVersion"], "1024")
        self.assertEqual(guards["/spec/template/spec/containers/1/image"], IMAGE)

    def test_interrupted_recovery_preserves_sole_apply_claim(self):
        self.assertEqual(atlas_patch(deployment(claim("Apply")), IMAGE), [])

    def test_ordinary_upgrade_only_repairs_duplicate_helm_claims(self):
        apply, update = claim("Apply"), claim("Update")
        for owners in ([], [update], [apply], [claim("Update", "other")]):
            with self.subTest(owners=owners):
                self.assertEqual(
                    atlas_patch(deployment(*owners), IMAGE, required=False), []
                )
        live = deployment(apply, update)
        self.assertEqual(
            atlas_patch(live, IMAGE, required=False), atlas_patch(live, IMAGE)
        )
        with self.assertRaises(ValueError):
            atlas_patch(
                deployment(apply, update, claim("Update", "other")),
                IMAGE,
                required=False,
            )

    def test_unexpected_or_missing_image_ownership_blocks_removal(self):
        apply, update = claim("Apply"), claim("Update")
        for owners in (
            [],
            [update],
            [update, claim("Apply", "other")],
            [apply, claim("Update", "other")],
            [apply, update, claim("Update", "other")],
            [apply, update, update],
            [apply, apply, update],
            [apply, update | {"apiVersion": "apps/v1beta1"}],
            [apply, update | {"fieldsType": "unknown"}],
            [apply, update | {"subresource": "status"}],
        ):
            with self.subTest(owners=owners), self.assertRaises(ValueError):
                atlas_patch(deployment(*owners), IMAGE)

    def test_reject_foreign_deployment_or_image_drift(self):
        for change in (
            {"name": "other"},
            {"namespace": "other"},
            {"uid": ""},
            {"resourceVersion": ""},
            {"deletionTimestamp": "2026-01-01T00:00:00Z"},
            {"annotations": {}},
            {"labels": {"app.kubernetes.io/managed-by": "other"}},
        ):
            live = deployment(claim("Apply"), claim("Update"))
            live["metadata"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                atlas_patch(live, IMAGE)
        with self.assertRaises(ValueError):
            atlas_patch(
                deployment(claim("Apply"), claim("Update")),
                IMAGE.replace("a" * 64, "c" * 64),
            )
        live = deployment(claim("Apply"), claim("Update"))
        live["spec"]["template"]["spec"]["containers"][0]["name"] = "atlas"
        with self.assertRaises(ValueError):
            atlas_patch(live, IMAGE)

    def test_explicit_image_overrides_do_not_trigger_repair(self):
        atlas = {
            "enabled": True,
            "useManagedImage": True,
            "image": "",
            "managedImage": IMAGE,
        }
        self.assertEqual(managed_image({"atlas": atlas}, {}), IMAGE)
        for override in (
            {"enabled": False},
            {"useManagedImage": False},
            {"image": IMAGE},
            {"managedImage": IMAGE},
        ):
            with self.subTest(override=override):
                self.assertFalse(
                    managed_image({"atlas": atlas | override}, {"atlas": override})
                )
        with self.assertRaises(ValueError):
            managed_image({"atlas": atlas | {"managedImage": "untrusted:latest"}}, {})

    def test_only_managed_arm64_failure_with_matching_chart_can_enter_recovery(self):
        release = {
            "name": "home-platform",
            "revision": "22",
            "chart": "home-platform-0.45.1",
            "app_version": SOURCE,
            "status": "failed",
        }
        self.assertEqual(
            verify_release([release], "0.45.1", True, SOURCE, "aarch64"),
            f"22 0.45.1 {SOURCE}",
        )
        self.assertEqual(
            verify_release([release], "0.46.1", True, "c" * 40, "aarch64"),
            f"22 0.45.1 {SOURCE}",
        )
        for managed, arch, change in (
            (False, "aarch64", {}),
            (True, "x86_64", {}),
            (True, "aarch64", {"name": "other"}),
            (True, "aarch64", {"status": "pending-upgrade"}),
            (True, "aarch64", {"app_version": "d" * 40}),
            (True, "aarch64", {"chart": "home-platform-0.46.1"}),
            (True, "aarch64", {"chart": "other-0.44.1"}),
            (True, "aarch64", {"revision": "-1"}),
        ):
            with (
                self.subTest(managed=managed, arch=arch, change=change),
                self.assertRaises(ValueError),
            ):
                verify_release([release | change], "0.45.1", managed, SOURCE, arch)

    def test_guard_uses_last_effective_image_including_unresolved_helm_tag(self):
        atlas = {"useManagedImage": True, "managedImage": LATEST}
        values = {"atlas": atlas}
        self.assertEqual(managed_image(values, {}), LATEST)
        live = deployment(claim("Apply"), claim("Update"))
        live["spec"]["template"]["spec"]["containers"][1]["image"] = LATEST
        patch = atlas_patch(live, LATEST)
        self.assertIn(
            {
                "op": "test",
                "path": "/spec/template/spec/containers/1/image",
                "value": LATEST,
            },
            patch,
        )
        with self.assertRaises(ValueError):
            atlas_patch(live, IMAGE)
        atlas["resolvedImage"] = IMAGE
        self.assertEqual(
            managed_image(values, {"atlas": {"resolvedImage": IMAGE}}), IMAGE
        )
        self.assertTrue(
            checks["managed_selection"](values, {"atlas": {"resolvedImage": IMAGE}})
        )
        for pin in ({"managedImage": IMAGE}, {"image": IMAGE}, {"enabled": False}):
            with self.subTest(pin=pin):
                self.assertFalse(checks["managed_selection"](values, {"atlas": pin}))
        for invalid in (LATEST, "untrusted:latest", "sha256:abc"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                atlas["resolvedImage"] = invalid
                managed_image(values, {})

    def test_failed_target_belongs_to_its_original_chart_and_revision(self):
        old = {"atlas": {"useManagedImage": True, "managedImage": IMAGE}}
        self.assertEqual(failed_image(old, {}, IMAGE), IMAGE)
        new = {
            "atlas": {
                "useManagedImage": True,
                "managedImage": LATEST,
                "resolvedImage": IMAGE,
            }
        }
        saved = {"atlas": {"resolvedImage": IMAGE}}
        self.assertEqual(failed_image(new, saved, LATEST), IMAGE)
        for values, overrides, published in (
            (old, {}, LATEST),
            (old, {}, IMAGE.replace("a" * 64, "d" * 64)),
            (new, {}, LATEST),
            (new, saved, IMAGE),
            (
                new,
                {"atlas": {"resolvedImage": IMAGE.replace("a" * 64, "d" * 64)}},
                LATEST,
            ),
            (new, {"atlas": {"resolvedImage": IMAGE, "image": IMAGE}}, LATEST),
        ):
            with (
                self.subTest(published=published, overrides=overrides),
                self.assertRaises(ValueError),
            ):
                failed_image(values, overrides, published)

    def test_failed_release_must_match_the_exact_conflict_and_published_chart(self):
        good = {
            "revision": 21,
            "status": "deployed",
            "chart": "home-platform-0.43.1",
            "app_version": "a" * 40,
        }
        failed = {
            "revision": 22,
            "status": "failed",
            "chart": "home-platform-0.45.1",
            "app_version": SOURCE,
            "description": CONFLICT,
        }

        def previous(history):
            return recovery_revision(history, "0.45.1", SOURCE, 22)

        self.assertEqual(previous([good, failed]), 21)
        for history in (
            [failed],
            [good | {"revision": 20}, failed],
            [good | {"status": "superseded"}, failed],
            [good | {"chart": "home-platform-0.46.1"}, failed],
            [good, failed | {"status": "pending-upgrade"}],
            [good, failed | {"revision": 23}],
            [good, failed | {"chart": "home-platform-0.44.1"}],
            [good, failed | {"app_version": "c" * 40}],
            [good, failed | {"description": CONFLICT + " and another conflict"}],
            [
                good,
                failed
                | {"description": CONFLICT.replace("platform-atlas", "postgres")},
            ],
            [good, failed | {"description": CONFLICT.replace('"helm"', '"other"')}],
        ):
            with self.subTest(history=history), self.assertRaises(ValueError):
                previous(history)
