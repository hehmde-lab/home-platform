import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/application-setup.sh"
ORIGIN = "https://portal.sample.ts.net"


class ApplicationSetupTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.script = root / "platform/scripts/application-setup.sh"
        self.script.parent.mkdir(parents=True)
        shutil.copy(SCRIPT, self.script)
        self.values = root / "sample/platform-values.yaml"
        self.values.parent.mkdir()
        self.values.write_text("{}")
        self.log = root / "upgrades"
        kubectl = root / "kubectl"
        kubectl.write_text("""#!/usr/bin/env python3
import os, sys
if sys.argv[1:] != ["-n", "platform", "get", "ingress", "platform-authentik-portal", "-o", "json"]:
    sys.exit(2)
print(os.environ["PORTAL"])
sys.exit(int(os.getenv("FAIL_PORTAL", "0")))
""")
        kubectl.chmod(0o755)
        helm = root / "helm"
        helm.write_text("""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if args[0] == "list":
    status = os.getenv("STATUS")
    print(json.dumps([{"name":"sample", "status":status, "chart":"application-0.1.0"}] if status else []))
elif args[0] == "get":
    print(json.dumps({"gateway":{"origin":os.environ["OLD_ORIGIN"],"routes":{"enabled":os.getenv("ACTIVE") == "true"}}}))
elif args[0] == "upgrade":
    with open(os.environ["LOG"], "a") as log:
        print(json.dumps(args), file=log)
    sys.exit(int(os.getenv("FAIL_UPGRADE", "0")))
else:
    sys.exit(2)
""")
        helm.chmod(0o755)
        self.env = {
            "APP_NAME": "sample",
            "PORTAL": self.portal("portal.sample.ts.net"),
            "OLD_ORIGIN": ORIGIN,
            "LOG": str(self.log),
            "PATH": f"{root}:{os.environ['PATH']}",
        }

    @staticmethod
    def portal(*hosts, controller="traefik"):
        rules = [{"host": host} for host in hosts]
        return json.dumps({"spec": {"ingressClassName": controller, "rules": rules}})

    def invoke(self, *args, success=True, **env):
        result = subprocess.run(
            [self.script, *args], env=self.env | env, capture_output=True, text=True
        )
        self.assertEqual(result.returncode == 0, success, result.stderr)
        if not self.log.exists():
            return []
        upgrades = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.log.unlink()
        return upgrades

    def test_deploy_waits_for_closed_registration_then_reuses_release(self):
        overrides = self.values.parent / "release inputs.yaml"
        overrides.write_text("{}")
        closed, opened = self.invoke(
            GATEWAY_ACCESS_VERIFIED="true", APP_OVERRIDES_FILE=str(overrides)
        )
        for args in (closed, opened):
            self.assertEqual(args[args.index("--namespace") + 1], "sample")
            self.assertIn("--wait-for-jobs", args)
            self.assertIn("gateway.automaticReconciliation=true", args)
            self.assertIn("gateway.registration.enabled=true", args)
            self.assertEqual(
                args[args.index("--set-string") + 1], f"gateway.origin={ORIGIN}"
            )
        self.assertEqual(Path(closed[closed.index("-f") + 1]).resolve(), self.values)
        self.assertIn(str(overrides), closed)
        self.assertIn("gateway.routes.enabled=false", closed)
        self.assertIn("gateway.policyConfigured=false", closed)
        self.assertIn("--reset-then-reuse-values", opened)
        self.assertNotIn("-f", opened)
        self.assertIn("gateway.routes.enabled=true", opened)
        self.assertIn("gateway.policyConfigured=true", opened)

    def test_activation_requires_approval_and_successful_registration(self):
        (closed,) = self.invoke()
        self.assertIn("gateway.routes.enabled=false", closed)
        self.assertFalse(self.invoke("activate", STATUS="deployed", success=False))
        approved = {"GATEWAY_ACCESS_VERIFIED": "true"}
        self.assertFalse(self.invoke("activate", success=False, **approved))
        self.assertFalse(
            self.invoke("activate", success=False, STATUS="failed", **approved)
        )
        self.values.unlink()
        (opened,) = self.invoke("activate", STATUS="deployed", **approved)
        self.assertIn("gateway.routes.enabled=true", opened)

    def test_failed_registration_stops_deployment(self):
        (closed,) = self.invoke(
            success=False, FAIL_UPGRADE="1", GATEWAY_ACCESS_VERIFIED="true"
        )
        self.assertIn("gateway.routes.enabled=false", closed)

    def test_updates_preserve_routes_unless_explicitly_restaged(self):
        active = {"STATUS": "deployed", "ACTIVE": "true"}
        self.assertFalse(self.invoke("register", success=False, **active))
        self.assertFalse(self.invoke(success=False, **active))
        (opened,) = self.invoke(GATEWAY_ACCESS_VERIFIED="true", **active)
        self.assertIn("gateway.routes.enabled=true", opened)
        closed, opened = self.invoke(
            ALLOW_ROUTE_DOWNTIME="true", GATEWAY_ACCESS_VERIFIED="true", **active
        )
        self.assertIn("gateway.routes.enabled=false", closed)
        self.assertIn("gateway.routes.enabled=true", opened)

    def test_invalid_inputs_and_pending_release_cannot_mutate(self):
        for name in ["", "../bad", "platform", "kube-system", "a" * 49]:
            self.assertFalse(self.invoke(success=False, APP_NAME=name))
        self.assertFalse(self.invoke(success=False, STATUS="pending-upgrade"))
        self.assertFalse(self.invoke(success=False, APP_OVERRIDES_FILE="missing"))
        self.assertFalse(self.invoke(success=False, GATEWAY_ACCESS_VERIFIED="yes"))

    def test_register_only_and_non_sibling_values(self):
        alternate = self.values.with_name("reviewed values.yaml")
        self.values.rename(alternate)
        (closed,) = self.invoke(
            "register", APP_VALUES_FILE=str(alternate), GATEWAY_ACCESS_VERIFIED="true"
        )
        self.assertIn(str(alternate), closed)
        self.assertIn("gateway.routes.enabled=false", closed)

    def test_failed_release_recovery_requires_explicit_restage(self):
        self.assertFalse(self.invoke(success=False, STATUS="failed"))
        (closed,) = self.invoke(STATUS="failed", ALLOW_ROUTE_DOWNTIME="true")
        self.assertIn("gateway.routes.enabled=false", closed)

    def test_missing_or_ambiguous_portal_never_upgrades(self):
        for portal in (
            "{}",
            self.portal(),
            self.portal("one.example.ts.net", "two.example.ts.net"),
            self.portal("host.example.ts.net", controller="other"),
            self.portal("host.example.ts.net,other=true"),
            self.portal("host.example.ts.net/app"),
            self.portal("host.example.com"),
        ):
            with self.subTest(portal=portal):
                self.assertFalse(self.invoke(success=False, PORTAL=portal))
        self.assertFalse(self.invoke(success=False, FAIL_PORTAL="1"))

    def test_changed_host_requires_new_closed_registration(self):
        migration = {
            "STATUS": "deployed",
            "PORTAL": self.portal("new.example.ts.net"),
            "GATEWAY_ACCESS_VERIFIED": "true",
        }
        self.assertFalse(self.invoke("activate", success=False, **migration))
        self.assertFalse(self.invoke(success=False, ACTIVE="true", **migration))
        (closed,) = self.invoke(
            "register", ACTIVE="true", ALLOW_ROUTE_DOWNTIME="true", **migration
        )
        self.assertIn("gateway.origin=https://new.example.ts.net", closed)
        self.assertIn("gateway.routes.enabled=false", closed)
