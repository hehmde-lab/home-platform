"""Exercise the Atlas launcher and bootstrap handoff without a live identity store."""

import os
import runpy
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

FILES = Path(__file__).resolve().parents[1] / "helm/home-platform/files"
UID = "a" * 64
ORIGIN = "https://platform-gateway.example.ts.net"
URL = ORIGIN + "/atlas/"
ICON = URL + ".well-known/app-icon.png"


class AtlasLauncherTests(unittest.TestCase):
    def setUp(self):
        self.apps = MagicMock()
        self.policies = MagicMock()
        self.bindings = MagicMock()
        self.transaction = MagicMock()
        self.app_parent = Mock()
        self.policy_parent = Mock()
        for parent in (self.app_parent, self.policy_parent):
            parent.objects.filter.return_value.exists.return_value = False
        modules = {
            "authentik.core.models": SimpleNamespace(Application=self.apps),
            "authentik.policies.expression.models": SimpleNamespace(
                ExpressionPolicy=self.policies
            ),
            "authentik.policies.models": SimpleNamespace(
                PolicyBinding=self.bindings,
                PolicyBindingModel=self.app_parent,
                Policy=self.policy_parent,
            ),
            "django.db": SimpleNamespace(transaction=self.transaction),
        }
        for model in (self.apps, self.policies, self.bindings):
            manager = model.objects
            manager.select_for_update.return_value = manager
            manager.including_expired.return_value = manager
            manager.filter.return_value.first.return_value = None
        with (
            patch.dict("sys.modules", modules),
            patch.dict(os.environ, ATLAS_ADMIN_UID=UID, ATLAS_LAUNCH_URL=""),
            patch("builtins.print"),
        ):
            script = runpy.run_path(str(FILES / "authentik-atlas.py"))
        self.configure = script["configure_atlas"]
        self.apps.objects.create.return_value.pk = script["ATLAS_ID"]
        self.policies.objects.create.return_value.pk = script["POLICY_ID"]
        self.apps.objects.create.assert_not_called()
        self.policies.objects.create.assert_not_called()

    def register(self, icon_enabled=False):
        self.configure(UID, URL, icon_enabled)
        app = self.apps.objects.create
        policy = self.policies.objects.create
        self.app = SimpleNamespace(
            **app.call_args.kwargs,
            pk=app.call_args.kwargs["pbm_uuid"],
            provider_id=None,
            meta_hide=False,
            save=Mock(),
        )
        self.policy = SimpleNamespace(
            **policy.call_args.kwargs, pk=policy.call_args.kwargs["policy_uuid"]
        )
        self.binding = SimpleNamespace(
            policy_id=self.policy.pk,
            user_id=None,
            group_id=None,
            order=0,
            enabled=True,
            expiring=False,
            negate=False,
            failure_result=False,
        )
        self.apps.objects.filter.return_value.first.return_value = self.app
        self.policies.objects.filter.return_value.first.return_value = self.policy
        self.bindings.objects.filter.return_value = [self.binding]
        self.bindings.objects.create.assert_called_once_with(
            target=app.return_value, policy=policy.return_value, order=0
        )

    def test_launcher_is_restricted_to_the_active_pinned_identity(self):
        self.register()
        self.assertEqual(self.app.name, "Atlas")
        self.assertEqual(self.app.slug, "atlas")
        self.assertEqual(self.app.meta_launch_url, URL)
        self.assertEqual(self.app.policy_engine_mode, "all")
        self.assertEqual(self.policy.name, "platform-atlas-administrator")
        scope = {}
        exec("def check(request):\n    " + self.policy.expression, scope)
        for uid, active, allowed in [
            (UID, True, True),
            (UID, False, False),
            ("b" * 64, True, False),
        ]:
            user = SimpleNamespace(uid=uid, is_active=active)
            self.assertIs(scope["check"](SimpleNamespace(user=user)), allowed)

    def test_repeat_hide_and_restore_keep_the_same_policy(self):
        self.register(icon_enabled=True)
        self.assertEqual(self.app.meta_icon, ICON)
        self.configure(UID, URL, True)
        self.app.save.assert_not_called()
        self.configure(UID, "", True)
        self.assertTrue(self.app.meta_hide)
        self.assertEqual(self.app.meta_launch_url, "")
        self.assertEqual(self.app.meta_icon, "")
        self.configure(UID, URL)
        self.assertFalse(self.app.meta_hide)
        self.assertEqual(self.app.meta_launch_url, URL)
        self.assertEqual(self.app.meta_icon, "")
        self.configure(UID, URL, True)
        self.assertEqual(self.app.meta_icon, ICON)
        self.assertIn("meta_icon", self.app.save.call_args.kwargs["update_fields"])
        for model in (self.apps, self.policies, self.bindings):
            model.objects.create.assert_called_once()

    def test_refuses_foreign_ownership_and_policy_drift(self):
        self.register()
        for obj, attr, value in [
            (self.app, "pk", uuid4()),
            (self.app, "provider_id", 1),
            (self.policy, "expression", "return True"),
            (self.binding, "enabled", False),
            (self.binding, "failure_result", True),
            (self.binding, "negate", True),
            (self.binding, "expiring", True),
        ]:
            with self.subTest(attr=attr), patch.object(obj, attr, value):
                with self.assertRaises(RuntimeError):
                    self.configure(UID, URL)
        for bindings in [[], [self.binding, self.binding]]:
            self.bindings.objects.filter.return_value = bindings
            with self.assertRaises(RuntimeError):
                self.configure(UID, URL)
        self.app.save.assert_not_called()

    def test_binding_failure_exits_the_transaction_with_an_error(self):
        self.bindings.objects.create.side_effect = RuntimeError("binding failed")
        with self.assertRaisesRegex(RuntimeError, "binding failed"):
            self.configure(UID, URL)
        transaction = self.transaction.atomic.return_value
        self.assertIs(transaction.__exit__.call_args.args[0], RuntimeError)

    def test_refuses_renamed_objects_with_reserved_identifiers(self):
        for parent in (self.app_parent, self.policy_parent):
            exists = parent.objects.filter.return_value.exists
            exists.return_value = True
            with self.assertRaises(RuntimeError):
                self.configure(UID, URL)
            exists.return_value = False
        self.apps.objects.create.assert_not_called()
        self.policies.objects.create.assert_not_called()

    def test_invalid_identity_and_launch_url_are_rejected_before_creation(self):
        for uid, url in [("bad", URL), (UID, "http://example.org/atlas/")]:
            with self.assertRaises(ValueError):
                self.configure(uid, url)
        self.apps.objects.create.assert_not_called()


class AtlasBootstrapTests(unittest.TestCase):
    def test_uses_verified_uid_and_rejects_wrong_gateway(self):
        bootstrap = Mock()
        bootstrap.request.return_value = {"data": {"administratorSubject": UID}}
        with (
            patch.dict("sys.modules", bootstrap=bootstrap),
            patch.dict(
                os.environ,
                HELM_RELEASE="home-platform",
                AUTHENTIK_WEB__BASE_URL=ORIGIN,
                ATLAS_LAUNCH_URL=URL,
            ),
            patch("subprocess.run") as run,
        ):
            run.return_value = SimpleNamespace(
                returncode=0, stdout="ATLAS_LAUNCHER_READY"
            )
            runpy.run_path(str(FILES / "atlas-bootstrap.py"), run_name="__main__")
            bootstrap.main.assert_called_once()
            env = run.call_args.kwargs["env"]
            self.assertEqual(env["ATLAS_ADMIN_UID"], UID)
            self.assertEqual(env["ATLAS_LAUNCH_URL"], URL)
            ensure = runpy.run_path(str(FILES / "atlas-bootstrap.py"))["ensure_atlas"]
            with patch.dict(os.environ, ATLAS_LAUNCH_URL="https://other.test/atlas/"):
                with self.assertRaises(RuntimeError):
                    ensure()
            bootstrap.subject_matches.return_value = False
            with self.assertRaises(RuntimeError):
                ensure()
            run.assert_called_once()
