import argparse
import copy
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gateway_deploy", ROOT / "scripts/application-gateway-deploy.py")
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


def args(**overrides):
    data = dict(release="example", namespace="example", platform_release="home-platform", chart_commit="a" * 40,
                origin="https://platform.tail1234.ts.net", image_digest=["frontend=sha256:" + "b" * 64],
                config=[], kubeconfig="/tmp/kube", context="trusted", timeout="10m", enable_shared_gateway=False,
                allow_platform_chart_change=False, acknowledge_exclusive_writer=True, confirm_complete_policy_visibility=True,
                import_timeout=300, authentik_token_file="unused", values="unused")
    data.update(overrides)
    return argparse.Namespace(**data)


def guard():
    owner = {"meta.helm.sh/release-name": "home-platform", "meta.helm.sh/release-namespace": "platform"}
    policy = {"metadata": {"annotations": owner}, "spec": {"failurePolicy": "Fail",
        "validations": [{"expression": "request.userInfo.groups.exists(g, g == 'system:masters')"}],
        "matchConditions": [{"expression": deploy.MATCH}], "matchConstraints": {"resourceRules": [{"apiGroups": [""],
        "apiVersions": ["v1"], "operations": ["CREATE", "UPDATE", "DELETE"], "resources": ["configmaps"]}]}}}
    binding = {"metadata": {"annotations": owner}, "spec": {"policyName": deploy.POLICY, "validationActions": ["Deny"]}}
    return policy, binding


class GatewayDeployTest(unittest.TestCase):
    def test_guard_requires_full_scope_and_denial(self):
        policy, binding = guard()
        self.assertTrue(deploy.guard_is_safe(policy, binding, "home-platform"))
        changed = copy.deepcopy(policy); changed["spec"]["validations"][0]["expression"] = "true"
        self.assertFalse(deploy.guard_is_safe(changed, binding, "home-platform"))
        changed = copy.deepcopy(policy); changed["spec"]["matchConstraints"]["namespaceSelector"] = {"matchLabels": {"skip": "true"}}
        self.assertFalse(deploy.guard_is_safe(changed, binding, "home-platform"))
        changed = copy.deepcopy(policy); changed["spec"]["matchConstraints"]["resourceRules"][0]["operations"] = ["CREATE"]
        self.assertFalse(deploy.guard_is_safe(changed, binding, "home-platform"))
        changed = copy.deepcopy(policy); changed["spec"]["matchConstraints"]["resourceRules"][0]["resourceNames"] = ["unrelated"]
        self.assertFalse(deploy.guard_is_safe(changed, binding, "home-platform"))
        changed = copy.deepcopy(binding); changed["spec"]["matchResources"] = {"namespaceSelector": {"matchLabels": {"skip": "true"}}}
        self.assertFalse(deploy.guard_is_safe(policy, changed, "home-platform"))
        changed = copy.deepcopy(binding); changed["spec"]["validationActions"] = ["Warn"]
        self.assertFalse(deploy.guard_is_safe(policy, changed, "home-platform"))

    def test_input_requires_all_immutable_images_and_nonsecret_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "values.yaml"
            path.write_text(yaml.safe_dump({"components": {"frontend": {}}, "gateway": {"originConfigKey": "PUBLIC_ORIGIN"}}))
            valid = args(values=str(path))
            _, images, config = deploy.parse_inputs(valid)
            self.assertEqual(config["PUBLIC_ORIGIN"], valid.origin)
            self.assertEqual(images["frontend"], "sha256:" + "b" * 64)
            for change in ({"image_digest": []}, {"image_digest": ["frontend=latest"]},
                           {"origin": "http://unsafe"}, {"chart_commit": "main"},
                           {"config": ["ACCESS_TOKEN=secret"]}, {"config": ["PUBLIC_ORIGIN=https://other.ts.net"]},
                           {"acknowledge_exclusive_writer": False}, {"confirm_complete_policy_visibility": False}):
                bad = vars(valid).copy(); bad.update(change)
                with self.assertRaises(deploy.DeploymentError):
                    deploy.parse_inputs(argparse.Namespace(**bad))

    def test_placeholder_origins_are_rejected_until_explicitly_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "values.yaml"
            path.write_text(yaml.safe_dump({"components": {"frontend": {}}, "applicationConfig": {"data": {
                "PUBLIC_ORIGIN": "https://lab.example", "LOGOUT_URL": "https://lab.example/logout"}},
                "gateway": {"originConfigKey": "PUBLIC_ORIGIN"}}))
            with self.assertRaises(deploy.DeploymentError):
                deploy.parse_inputs(args(values=str(path)))
            _, _, config = deploy.parse_inputs(args(values=str(path), config=["LOGOUT_URL=https://platform.tail1234.ts.net/logout"]))
            self.assertEqual(config["PUBLIC_ORIGIN"], "https://platform.tail1234.ts.net")

    def test_active_update_preserves_acknowledgment_and_never_disables_routes(self):
        a = args(); op = deploy.Operator(a, {}, {"frontend": "sha256:" + "b" * 64}, {}, "platform", "app")
        ack = "c" * 64
        op.obj = lambda *unused: {"metadata": {"name": "example"}}
        op.preflight_application = lambda *unused: None
        op.preflight_identity = lambda: None
        op.ensure_platform = lambda: None
        op.release = lambda *unused: {"status": "deployed"}
        op.release_values = lambda *unused: {"gateway": {"routes": {"enabled": True}, "policyConfigured": True, "acknowledgedBlueprintSha256": ack}}
        op.slot_hash = lambda: ack
        applied = []
        op.apply = applied.append
        op.dry_run = lambda *unused: None
        op.reconcile_identity = lambda *unused: None
        op.deploy()
        self.assertEqual(len(applied), 1)
        self.assertIn("gateway.routes.enabled=true", applied[0])
        self.assertIn("gateway.policyConfigured=true", applied[0])
        self.assertNotIn("gateway.routes.enabled=false", applied[0])
        op.slot_hash = lambda: "d" * 64
        with self.assertRaises(deploy.DeploymentError):
            op.deploy()
        self.assertEqual(len(applied), 1)

    def test_new_install_stops_when_identity_reconciliation_fails(self):
        a = args(); op = deploy.Operator(a, {}, {"frontend": "sha256:" + "b" * 64}, {}, "platform", "app")
        op.obj = lambda *unused: {"metadata": {"name": "example"}}
        op.preflight_application = lambda *unused: None
        op.preflight_identity = lambda: None
        op.ensure_platform = lambda: None
        op.release = lambda *unused: None
        applied = []
        op.apply = applied.append
        op.slot_hash = lambda: "c" * 64
        def fail(_):
            raise deploy.DeploymentError("identity unavailable")
        op.reconcile_identity = fail
        with self.assertRaises(deploy.DeploymentError):
            op.deploy()
        self.assertEqual(len(applied), 1)
        self.assertTrue(all("gateway.routes.enabled=false" in item for item in applied))

    def test_new_install_activates_only_after_verification(self):
        a = args(); op = deploy.Operator(a, {}, {"frontend": "sha256:" + "b" * 64}, {}, "platform", "app")
        op.obj = lambda *unused: {"metadata": {"name": "example"}}
        op.preflight_application = lambda *unused: None
        op.preflight_identity = lambda: None
        op.ensure_platform = lambda: None
        op.release = lambda *unused: None
        op.slot_hash = lambda: "c" * 64
        op.reconcile_identity = lambda *unused: None
        applied = []; op.apply = applied.append
        op.deploy()
        self.assertEqual(len(applied), 2)
        self.assertIn("gateway.routes.enabled=false", applied[0])
        self.assertIn("gateway.routes.enabled=true", applied[1])
        self.assertIn("gateway.acknowledgedBlueprintSha256=" + "c" * 64, applied[1])

    def test_changed_registration_during_reconciliation_keeps_routes_disabled(self):
        a = args(); op = deploy.Operator(a, {}, {"frontend": "sha256:" + "b" * 64}, {}, "platform", "app")
        op.obj = lambda *unused: {"metadata": {"name": "example"}}
        op.preflight_application = lambda *unused: None
        op.preflight_identity = lambda: None
        op.ensure_platform = lambda: None
        op.release = lambda *unused: None
        hashes = iter(["c" * 64, "d" * 64]); op.slot_hash = lambda: next(hashes)
        op.reconcile_identity = lambda *unused: None
        applied = []; op.apply = applied.append
        with self.assertRaises(deploy.DeploymentError):
            op.deploy()
        self.assertEqual(len(applied), 1)
        self.assertIn("gateway.routes.enabled=false", applied[0])

    def test_legacy_resources_refuse_migration(self):
        a = args(); op = deploy.Operator(a, {}, {}, {}, "platform", "app")
        op.no_legacy_application_resources = lambda: False
        op.platform_upgrade = lambda _: self.fail("legacy migration must not upgrade")
        with self.assertRaises(deploy.DeploymentError):
            op.prepare_clean_platform({}, {})

    def test_clean_platform_stages_guard_and_explicit_gateway(self):
        a = args(enable_shared_gateway=True); op = deploy.Operator(a, {}, {}, {}, "platform", "app")
        op.no_legacy_application_resources = lambda: True
        isolation = {"spec": {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "traefik"}}, "policyTypes": ["Ingress"],
                     "ingress": [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "tailscale"}},
                                            "podSelector": {"matchLabels": {"home-platform.hehmde.dev/gateway-proxy": "platform-gateway"}}}],
                                  "ports": [{"protocol": "TCP", "port": "web"}]}]}}
        op.obj = lambda *unused: isolation
        upgrades = []; op.platform_upgrade = upgrades.append
        auth = {"enabled": False, "tailscale": {"enabled": True, "httpsIngress": True, "isolationManaged": True, "isolationAcknowledged": True}}
        identity = {"baseUrl": a.origin, "policyConfigured": True}
        op.prepare_clean_platform(auth, identity)
        self.assertEqual(len(upgrades), 1)
        self.assertIn("identity.authentik.applicationRegistrationGuardEnabled=true", upgrades[0])
        self.assertIn("authorization.applicationOwnedGateway=true", upgrades[0])
        self.assertIn("authorization.enabled=true", upgrades[0])
        a.enable_shared_gateway = False
        with self.assertRaises(deploy.DeploymentError):
            op.prepare_clean_platform(auth, identity)
        self.assertEqual(len(upgrades), 1)
        a.enable_shared_gateway = True
        isolation["spec"]["ingress"] = []
        with self.assertRaises(deploy.DeploymentError):
            op.prepare_clean_platform(auth, identity)
        self.assertEqual(len(upgrades), 1)

    def test_resume_installed_guard_only_enables_missing_slot(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "Chart.yaml").write_text("name: home-platform\nversion: 0.1.0\n")
            a = args(); op = deploy.Operator(a, {}, {}, {}, tmp, "app")
            current = {"authorization": {"enabled": True, "applicationOwnedGateway": True, "domain": a.origin[8:],
                       "authHost": a.origin[8:], "tailscale": {"httpsIngress": True}}, "identity": {"authentik": {
                       "enabled": True, "applicationRegistrationGuardEnabled": True, "applicationRegistrationSlotEnabled": False}}}
            op.release = lambda *unused: {"status": "deployed", "chart": "home-platform-0.1.0"}
            op.release_values = lambda *unused: current
            op.require_secret = lambda *unused: None
            policy, binding = guard()
            def obj(kind, name, namespace=None):
                if kind == "validatingadmissionpolicy": return policy
                if kind == "validatingadmissionpolicybinding": return binding
                return None
            op.obj = obj
            op.kube = lambda *unused: {"status": {"userInfo": {"groups": ["system:masters"]}}}
            changes = []; op.platform_upgrade = changes.append
            with patch.object(deploy, "run", return_value=""):
                op.ensure_platform()
            self.assertEqual(changes, [["identity.authentik.applicationRegistrationSlotEnabled=true"]])
            policy["spec"]["matchConstraints"]["resourceRules"][0]["resourceNames"] = ["unrelated"]
            with patch.object(deploy, "run", return_value=""), self.assertRaises(deploy.DeploymentError):
                op.ensure_platform()
            self.assertEqual(len(changes), 1)

    def test_existing_slot_before_mount_stops_without_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "Chart.yaml").write_text("name: home-platform\nversion: 0.1.0\n")
            a = args(); op = deploy.Operator(a, {}, {}, {}, tmp, "app")
            current = {"authorization": {"enabled": True, "applicationOwnedGateway": True, "domain": a.origin[8:],
                       "authHost": a.origin[8:], "tailscale": {"httpsIngress": True}}, "identity": {"authentik": {
                       "enabled": True, "applicationRegistrationGuardEnabled": True, "applicationRegistrationSlotEnabled": False}}}
            op.release = lambda *unused: {"status": "deployed", "chart": "home-platform-0.1.0"}
            op.release_values = lambda *unused: current
            op.require_secret = lambda *unused: None
            policy, binding = guard()
            op.obj = lambda kind, *unused: policy if kind == "validatingadmissionpolicy" else binding if kind == "validatingadmissionpolicybinding" else {"metadata": {"name": deploy.SLOT}}
            op.kube = lambda *unused: {"status": {"userInfo": {"groups": ["system:masters"]}}}
            op.platform_upgrade = lambda _: self.fail("must not mount a preexisting slot")
            with self.assertRaises(deploy.DeploymentError):
                op.ensure_platform()

    def test_config_override_cannot_inject_helm_assignments(self):
        a = args(); op = deploy.Operator(a, {}, {"frontend": "sha256:" + "b" * 64}, {"PUBLIC_URL": "one,other.key=true"}, "platform", "app")
        command = op.app_command(False)
        index = command.index("--set-json")
        self.assertEqual(command[index + 1], 'applicationConfig.data.PUBLIC_URL="one,other.key=true"')

    def test_pull_secret_precedence_and_namespace_preflight(self):
        defaults = {"registryPullSecret": {"enabled": False, "name": "ghcr-pull"}, "platform": {"imagePullSecrets": None}, "imagePullSecrets": None}
        saved = {"registryPullSecret": {"enabled": True}, "imagePullSecrets": [{"name": "old-pull"}]}
        file_values = {"imagePullSecrets": [], "platform": {"imagePullSecrets": [{"name": "platform-pull"}]}}
        effective = deploy.merge_values(deploy.merge_values(defaults, saved), file_values)
        self.assertEqual(deploy.effective_pull_names(effective, "application"), [])
        self.assertEqual(deploy.effective_pull_names(effective, "platform"), ["platform-pull"])
        effective = deploy.merge_values(effective, {"imagePullSecrets": None, "platform": {"imagePullSecrets": None}})
        self.assertEqual(deploy.effective_pull_names(effective, "application"), ["ghcr-pull"])
        self.assertEqual(deploy.effective_pull_names(effective, "platform"), ["ghcr-pull"])

    def test_missing_pull_secret_stops_before_platform_changes(self):
        a = args(); values = {"registryPullSecret": {"enabled": True}, "infrastructure": {"database": {"enabled": True}}}
        op = deploy.Operator(a, values, {"frontend": "sha256:" + "b" * 64}, {}, "platform", ROOT / "helm/application")
        op.obj = lambda *unused: {"metadata": {"name": "example"}}
        op.release = lambda *unused: None
        calls = []
        def kube(*cmd, **kwargs):
            calls.append(cmd)
            return None
        op.kube = kube
        op.ensure_platform = lambda: self.fail("must not change the platform with a missing pull Secret")
        with patch.object(deploy.sys.stdin, "isatty", return_value=True), self.assertRaises(deploy.DeploymentError):
            op.deploy()
        self.assertIn(("-n", "example", "get", "secret", "ghcr-pull", "--ignore-not-found", "-o", "name"), calls)

    def test_preflight_checks_pull_and_provisioning_secrets_by_namespace(self):
        a = args(); values = {"registryPullSecret": {"enabled": True}, "infrastructure": {
            "database": {"enabled": True}, "media": {"enabled": True}}, "platformBootstrap": {"enabled": True}}
        op = deploy.Operator(a, values, {"frontend": "sha256:" + "b" * 64}, {}, "platform", ROOT / "helm/application")
        checked = []; op.require_secret = lambda namespace, name: checked.append((namespace, name))
        op.obj = lambda *unused: {"immutable": True, "data": {"administratorSubject": "a" * 64}}
        with patch.object(deploy, "run", return_value=""):
            op.preflight_application(None)
        self.assertEqual(checked, [("example", "ghcr-pull"), ("platform", "ghcr-pull"),
                                   ("platform", "platform-postgres-admin"), ("platform", "platform-silo-admin")])

    def test_offline_helm_preflight_rejects_invalid_infrastructure_before_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "values.yaml"
            values = {"components": {"frontend": {"image": {"repository": "example/frontend", "tag": "test"},
                       "service": {"port": 80, "targetPort": 8080}}}, "infrastructure": {"useNameConventions": True,
                       "database": {"enabled": True, "name": "example_db", "username": "bad-name", "clientComponents": ["frontend"]}}}
            path.write_text(yaml.safe_dump(values))
            a = args(values=str(path)); op = deploy.Operator(a, values, {"frontend": "sha256:" + "b" * 64}, {}, "platform", ROOT / "helm/application")
            op.require_secret = lambda *unused: None
            with self.assertRaises(deploy.DeploymentError):
                op.preflight_application(None)
            values["infrastructure"]["database"]["username"] = "example_user"
            path.write_text(yaml.safe_dump(values))
            op.preflight_application(None)

    def test_helm_parses_config_override_as_one_literal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "values.yaml"
            path.write_text(yaml.safe_dump({"applicationConfig": {"enabled": True, "data": {"PUBLIC_URL": "old"}}}))
            cmd = ["helm", "template", "example", str(ROOT / "helm/application"), "-n", "example", "-f", str(path),
                   "--set-json", 'applicationConfig.data.PUBLIC_URL="one,other.key=true"']
            result = subprocess.run(cmd, capture_output=True, text=True, check=True)
            resources = [r for r in yaml.safe_load_all(result.stdout) if r]
            config = next(r for r in resources if r["kind"] == "ConfigMap" and "PUBLIC_URL" in r.get("data", {}))
            self.assertEqual(config["data"]["PUBLIC_URL"], "one,other.key=true")


if __name__ == "__main__":
    unittest.main()
