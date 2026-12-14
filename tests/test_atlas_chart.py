import pathlib
import subprocess
import unittest

import yaml

CHART = pathlib.Path(__file__).resolve().parents[1] / "helm" / "home-platform"
HOST = "platform-gateway.example.ts.net"
IMAGE = "ghcr.io/hehmde-lab/home-platform/atlas@sha256:" + "a" * 64
VALUES = {
    "identity": {
        "authentik": {
            "enabled": True,
            "bootstrap": {
                "automated": True,
                "apiEndpoints": [{"address": "192.0.2.1", "port": 6443}],
            },
            "policyConfigured": True,
            "baseUrl": f"https://{HOST}",
        }
    },
    "authorization": {
        "enabled": True,
        "applicationOwnedGateway": True,
        "applicationOwnedGatewayMigrationAcknowledged": True,
        "domain": HOST,
        "authHost": HOST,
        "tailscale": {
            "enabled": True,
            "httpsIngress": True,
            "isolationManaged": True,
            "isolationAcknowledged": True,
        },
    },
    "atlas": {
        "image": IMAGE,
        "apiEndpoints": [{"address": "192.0.2.1", "port": 6443}],
    },
}


class AtlasChartTest(unittest.TestCase):
    def render(self, values=VALUES, *settings, valid=True, all_resources=False):
        result = subprocess.run(
            [
                "helm",
                "template",
                "home-platform",
                str(CHART),
                "-n",
                "platform",
                "-f",
                "-",
                *settings,
            ],
            input=yaml.safe_dump(values),
            capture_output=True,
            text=True,
        )
        if not valid:
            self.assertNotEqual(result.returncode, 0)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return [
            d
            for d in yaml.safe_load_all(result.stdout)
            if d and (all_resources or "atlas" in d["metadata"]["name"])
        ]

    def test_disabled_and_fail_closed(self):
        self.assertEqual(self.render({}), [])
        for setting, message in [
            ("atlas.routing=broken", "atlas.routing must"),
            ("atlas.routing=enabled,authorization.enabled=false", "isolated Tailscale"),
            ("atlas.routing=enabled,atlas.enabled=false", "atlas.enabled=true"),
            ("atlas.routing=enabled,atlas.image=", "atlas.enabled=true"),
            ("networkPolicy.defaultDenyIngress=false", "default deny ingress"),
            ("identity.authentik.bootstrap.automated=false", "administrator subject"),
            ("identity.authentik.policyConfigured=false", "policyConfigured"),
            (
                "atlas.routing=enabled,authorization.tailscale.isolationManaged=false",
                "isolated Tailscale",
            ),
            ("atlas.image=latest", "pinned by digest"),
            ("atlas.namespaces=null", "nonempty list"),
            ("atlas.namespaces={*,other}", "wildcard"),
            ("atlas.namespaces={invalid.name}", "invalid Atlas namespace"),
        ]:
            with self.subTest(setting=setting):
                self.assertIn(
                    message, self.render(VALUES, "--set", setting, valid=False)
                )

    def test_strict_boolean_values(self):
        for key in [
            "atlas.enabled",
            "authorization.enabled",
            "authorization.tailscale.httpsIngress",
            "authorization.tailscale.isolationAcknowledged",
            "authorization.tailscale.publishIngress",
            "networkPolicy.enabled",
            "identity.authentik.bootstrap.automated",
            "identity.authentik.policyConfigured",
        ]:
            with self.subTest(key=key):
                self.assertIn(
                    "boolean",
                    self.render(VALUES, "--set-string", key + "=false", valid=False),
                )

    def test_no_install_without_image_or_when_disabled(self):
        for setting in ["atlas.enabled=false", "atlas.image="]:
            self.assertEqual(self.render(VALUES, "--set", setting), [])

    def test_internal_mode_has_no_gateway_access(self):
        for setting in [
            "atlas.routing=disabled",
            "authorization.enabled=false",
            "authorization.tailscale.isolationManaged=false",
            "authorization.enabled=false,authorization.tailscale.isolationAcknowledged=false,authorization.tailscale.httpsIngress=false,authorization.tailscale.isolationManaged=false,authorization.tailscale.enabled=false",
        ]:
            with self.subTest(setting=setting):
                items = {d["kind"]: d for d in self.render(VALUES, "--set", setting)}
                self.assertNotIn("Ingress", items)
                self.assertNotIn("Middleware", items)
                self.assertEqual(items["Service"]["spec"]["type"], "ClusterIP")
                policy = items["NetworkPolicy"]["spec"]
                self.assertEqual(policy["ingress"], [])
                self.assertEqual(
                    policy["egress"][0]["to"], [{"ipBlock": {"cidr": "192.0.2.1/32"}}]
                )
                self.assertIn("Deployment", items)

    def test_single_upgrade_preserves_publication_choice(self):
        for publish in [True, False]:
            docs = self.render(
                VALUES,
                "--is-upgrade",
                "--set",
                "atlas.routing=enabled,authorization.tailscale.publishIngress="
                + str(publish).lower(),
                all_resources=True,
            )
            routes = {d["metadata"]["name"] for d in docs if d["kind"] == "Ingress"}
            self.assertEqual("platform-tailscale-gateway" in routes, publish)
            self.assertIn("platform-atlas", routes)
            self.assertTrue(
                any(
                    d["kind"] == "Job"
                    and d["metadata"]["name"].startswith(
                        "platform-authentik-bootstrap-"
                    )
                    for d in docs
                )
            )

    def test_authenticated_route_and_pinned_administrator(self):
        objects = {
            d["metadata"]["name"]: d["spec"]
            for d in self.render()
            if d["kind"] == "Middleware"
        }
        self.assertEqual(
            objects["atlas-clear-uid"]["headers"]["customRequestHeaders"],
            {"X-Authentik-Uid": ""},
        )
        auth = objects["atlas-auth"]["forwardAuth"]
        self.assertEqual(auth["authResponseHeaders"], ["X-Authentik-Uid"])
        self.assertEqual(
            auth["address"],
            "http://platform-authentik.platform.svc.cluster.local:9000/outpost.goauthentik.io/auth/traefik",
        )
        items = {d["kind"]: d for d in self.render()}
        route = items["Ingress"]
        self.assertEqual(
            route["metadata"]["annotations"][
                "traefik.ingress.kubernetes.io/router.priority"
            ],
            "10000",
        )
        self.assertEqual(
            route["metadata"]["annotations"][
                "traefik.ingress.kubernetes.io/router.middlewares"
            ],
            "platform-platform-external-https@kubernetescrd,platform-atlas-clear-uid@kubernetescrd,platform-atlas-auth@kubernetescrd",
        )
        self.assertEqual(
            [
                (p["path"], p["pathType"])
                for p in route["spec"]["rules"][0]["http"]["paths"]
            ],
            [("/atlas", "Exact"), ("/atlas/", "Prefix")],
        )
        container = items["Deployment"]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["image"], IMAGE)
        env = {e["name"]: e for e in container["env"]}
        self.assertEqual(
            env["ATLAS_ADMIN_UID"]["valueFrom"]["configMapKeyRef"],
            {"name": "platform-bootstrap", "key": "administratorSubject"},
        )
        self.assertEqual(env["ATLAS_NAMESPACES"]["value"], "platform")
        policy = items["NetworkPolicy"]["spec"]
        self.assertEqual(
            policy["podSelector"]["matchLabels"], items["Service"]["spec"]["selector"]
        )
        self.assertEqual(
            policy["ingress"],
            [
                {
                    "from": [
                        {
                            "namespaceSelector": {
                                "matchLabels": {
                                    "kubernetes.io/metadata.name": "kube-system"
                                }
                            },
                            "podSelector": {
                                "matchLabels": {"app.kubernetes.io/name": "traefik"}
                            },
                        }
                    ],
                    "ports": [{"protocol": "TCP", "port": 8080}],
                }
            ],
        )
        self.assertEqual(
            policy["egress"],
            [
                {
                    "to": [{"ipBlock": {"cidr": "192.0.2.1/32"}}],
                    "ports": [{"protocol": "TCP", "port": 6443}],
                }
            ],
        )

    def test_namespaced_and_explicit_global_read_only_access(self):
        for names, kind, scope in [
            ("{platform,example}", "Role", {"platform", "example"}),
            ("{*}", "ClusterRole", {None}),
        ]:
            docs = self.render(VALUES, "--set", "atlas.namespaces=" + names)
            by_kind = {d["kind"]: d for d in docs}
            self.assertEqual(
                by_kind["Deployment"]["spec"]["template"]["spec"]["containers"][0][
                    "env"
                ][0]["value"],
                names[1:-1],
            )
            for suffix in ["", "Binding"]:
                self.assertEqual(
                    {
                        (d["kind"], d["metadata"].get("namespace"))
                        for d in docs
                        if d["kind"].endswith("Role" + suffix)
                    },
                    {(kind + suffix, ns) for ns in scope},
                )
            self.assertEqual(by_kind[kind + "Binding"]["roleRef"]["kind"], kind)
            self.assertEqual(
                by_kind[kind]["rules"],
                [
                    {"apiGroups": [""], "resources": ["services"], "verbs": ["list"]},
                    {
                        "apiGroups": ["apps"],
                        "resources": ["deployments"],
                        "verbs": ["list"],
                    },
                    {
                        "apiGroups": ["networking.k8s.io"],
                        "resources": ["ingresses", "networkpolicies"],
                        "verbs": ["list"],
                    },
                ],
            )
