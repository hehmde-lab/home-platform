import copy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def render(*extra):
    args = [
        "helm",
        "template",
        "home-platform",
        "helm/home-platform",
        "-n",
        "platform",
        "--set",
        "identity.authentik.enabled=true",
        "--set",
        "identity.authentik.baseUrl=https://auth.test.example",
        "--set",
        "identity.authentik.applicationRegistrationGuardEnabled=true",
        "--set",
        "authorization.enabled=true",
        "--set",
        "authorization.applicationOwnedGateway=true",
        "--set",
        "authorization.applicationOwnedGatewayMigrationAcknowledged=true",
        "--set",
        "authorization.domain=test.example",
        "--set",
        "authorization.authHost=auth.test.example",
        "--set",
        "authorization.tlsSecretName=test",
        "--set",
        "identity.authentik.policyConfigured=true",
        *extra,
    ]
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [r for r in yaml.safe_load_all(result.stdout) if isinstance(r, dict)]


class ReconcilerPlatformTest(unittest.TestCase):
    def test_mobile_listener_is_private_and_has_no_credentials(self):
        resources = render(
            "--set",
            "identity.authentik.reconciler.enabled=true,identity.authentik.mobileAuth=true",
            "--set",
            "identity.authentik.reconciler.apiEndpoints[0].address=10.0.0.1",
            "--set",
            "identity.authentik.reconciler.apiEndpoints[0].port=443",
        )
        mobile = {
            r["kind"]: r
            for r in resources
            if r["metadata"]["name"] == "platform-mobile-auth"
        }
        self.assertEqual(
            set(mobile), {"Service", "ConfigMap", "Deployment", "NetworkPolicy"}
        )
        pod = mobile["Deployment"]["spec"]["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertNotIn("secret", str(pod).lower())
        self.assertIn("traefik", str(mobile["NetworkPolicy"]["spec"]["ingress"]))
        self.check_listener_activation(mobile)

    def check_listener_activation(self, mobile):
        for resource in mobile.values():
            resource["metadata"]["annotations"] = {
                "meta.helm.sh/release-name": "home-platform",
                "meta.helm.sh/release-namespace": "platform",
            }
        deployment = mobile["Deployment"]
        deployment["metadata"]["generation"] = 1
        deployment["spec"]["replicas"] = 1
        deployment["status"] = dict(
            replicas=1, updatedReplicas=1, availableReplicas=1, observedGeneration=1
        )
        mobile["Service"]["spec"]["type"] = "ClusterIP"
        data = dict(
            origin="https://auth.test.example",
            deployment=deployment,
            config=mobile["ConfigMap"],
            service=mobile["Service"],
            policy=mobile["NetworkPolicy"],
        )
        with tempfile.TemporaryDirectory() as root:
            chart = Path(root)
            (chart / "templates").mkdir()
            (chart / "Chart.yaml").write_text(
                "apiVersion: v2\nname: mobile\nversion: 0.1.0\n"
            )
            shutil.copy(
                ROOT / "helm/application/templates/_gateway-mobile.tpl",
                chart / "templates",
            )
            (chart / "templates/test.yaml").write_text(
                '{{ include "application.verifyMobileListener" .Values }}'
            )
            for mutation in (
                None,
                lambda x: x["config"]["data"].update({"mobile_auth.py": "return 204"}),
                lambda x: x["service"]["spec"]["selector"].update(app="untrusted"),
                lambda x: x["service"]["spec"]["ports"][0].update(targetPort=9000),
                lambda x: x["deployment"]["spec"]["template"]["spec"]["containers"][
                    0
                ].update(image="untrusted"),
                lambda x: x["policy"]["spec"].update(ingress=[{}]),
                lambda x: x["policy"]["spec"].update(egress=[{}]),
                lambda x: x["deployment"]["status"].update(availableReplicas=0),
                lambda x: x["deployment"]["spec"]["template"]["spec"].update(
                    hostNetwork=True
                ),
            ):
                values = copy.deepcopy(data)
                if mutation:
                    mutation(values)
                result = subprocess.run(
                    ["helm", "template", "test", root, "-f", "-"],
                    input=yaml.safe_dump(values),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    result.returncode == 0, mutation is None, result.stderr
                )

    def test_opt_in_requires_platform_gateway_and_api_endpoints(self):
        result = subprocess.run(
            [
                "helm",
                "template",
                "home-platform",
                "helm/home-platform",
                "-n",
                "platform",
                "--set",
                "identity.authentik.reconciler.enabled=true",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires protected app-owned platform gateway", result.stderr)

    def test_disabled_does_not_create_privileged_resources(self):
        resources = render()
        self.assertFalse(
            any(
                r.get("metadata", {}).get("name") == "platform-authentik-reconciler"
                for r in resources
            )
        )
        guard = next(
            r
            for r in resources
            if r.get("kind") == "ValidatingAdmissionPolicy"
            and r["metadata"]["name"] == "platform-protect-workloads"
        )
        self.assertNotIn(
            "platform-authentik-reconciler",
            guard["spec"]["validations"][0]["expression"],
        )

    def test_opt_in_restricts_rbac_lock_and_network(self):
        resources = render(
            "--set",
            "identity.authentik.reconciler.enabled=true",
            "--set",
            "identity.authentik.reconciler.apiEndpoints[0].address=10.0.0.1",
            "--set",
            "identity.authentik.reconciler.apiEndpoints[0].port=443",
        )

        def get(kind, name):
            return next(
                r
                for r in resources
                if r.get("kind") == kind and r.get("metadata", {}).get("name") == name
            )

        sa = get("ServiceAccount", "platform-authentik-reconciler")
        self.assertFalse(sa["automountServiceAccountToken"])
        rules = get("Role", "platform-authentik-reconciler")["rules"]
        self.assertEqual(
            rules[0]["resourceNames"][:3],
            [
                "platform-application-registration",
                "platform-authentik-outpost-writer-lock",
                "platform-authentik-reconciler-evidence",
            ],
        )
        self.assertEqual(rules[1]["verbs"], ["create"])
        self.assertEqual(
            rules[2]["resourceNames"], ["platform-authentik-outpost-writer-lock"]
        )
        self.assertEqual(
            rules[3]["resourceNames"],
            ["platform-authentik-reconciler-evidence"]
            + [f"platform-authentik-reconciler-evidence-{i}" for i in range(1, 8)],
        )
        self.assertEqual(
            rules[0]["resourceNames"][3:],
            [
                name
                for i in range(1, 8)
                for name in (
                    f"platform-application-registration-{i}",
                    f"platform-authentik-reconciler-evidence-{i}",
                )
            ],
        )
        self.assertEqual(rules[3]["verbs"], ["update"])
        self.assertFalse(any("secrets" in rule["resources"] for rule in rules))
        guard = get(
            "ValidatingAdmissionPolicy", "platform-protect-authentik-reconciler"
        )
        self.assertEqual(guard["spec"]["failurePolicy"], "Fail")
        expr = guard["spec"]["validations"][0]["expression"]
        self.assertIn("system:masters", expr)
        self.assertIn(
            "system:serviceaccount:platform:platform-authentik-reconciler", expr
        )
        self.assertIn("platform-authentik-outpost-writer-lock", expr)
        self.assertIn(
            "request.operation == 'UPDATE' && request.name.matches('^platform-authentik-reconciler-evidence(-[1-9][0-9]{0,2})?$')",
            expr,
        )
        match = guard["spec"]["matchConditions"][0]["expression"]
        self.assertIn(
            "request.resource.resource == 'configmaps' && request.userInfo.username == 'system:serviceaccount:platform:platform-authentik-reconciler'",
            match,
        )
        binding = get(
            "ValidatingAdmissionPolicyBinding", "platform-protect-authentik-reconciler"
        )
        self.assertEqual(binding["spec"]["validationActions"], ["Deny"])
        evidence = get(
            "ValidatingAdmissionPolicy",
            "platform-protect-authentik-reconciler-evidence",
        )
        self.assertEqual(evidence["spec"]["failurePolicy"], "Fail")
        self.assertIn(
            "size(object.data) == 12", evidence["spec"]["validations"][0]["expression"]
        )
        self.assertIn("code-sha256", evidence["spec"]["validations"][0]["expression"])
        self.assertEqual(
            get(
                "ValidatingAdmissionPolicyBinding",
                "platform-protect-authentik-reconciler-evidence",
            )["spec"]["validationActions"],
            ["Deny"],
        )
        for name in (
            "platform-protect-authentik-reconciler-pods",
            "platform-protect-authentik-reconciler-token",
            "platform-protect-authentik-reconciler-network",
        ):
            self.assertEqual(
                get("ValidatingAdmissionPolicy", name)["spec"]["failurePolicy"], "Fail"
            )
            self.assertEqual(
                get("ValidatingAdmissionPolicyBinding", name)["spec"][
                    "validationActions"
                ],
                ["Deny"],
            )
        workload = get("ValidatingAdmissionPolicy", "platform-protect-workloads")
        self.assertIn(
            "platform-authentik-outpost-writer-lock",
            workload["spec"]["validations"][0]["expression"],
        )
        policy = get("NetworkPolicy", "platform-authentik-reconciler")["spec"]
        self.assertEqual(policy["ingress"], [])
        self.assertEqual(
            policy["podSelector"]["matchLabels"],
            {"home-platform.hehmde.dev/authentik-reconciler": "true"},
        )
        self.assertEqual(len(policy["egress"]), 3)
        self.assertEqual(policy["egress"][2]["to"][0]["ipBlock"]["cidr"], "10.0.0.1/32")
        server = get("NetworkPolicy", "platform-authentik-server")["spec"]
        self.assertTrue(
            any(
                rule.get("from", [{}])[0]
                .get("podSelector", {})
                .get("matchLabels", {})
                .get("home-platform.hehmde.dev/authentik-reconciler")
                == "true"
                for rule in server["ingress"]
            )
        )


if __name__ == "__main__":
    unittest.main()
