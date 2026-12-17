import pathlib
import subprocess
import unittest
from copy import deepcopy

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

    def test_api_egress_overrides_are_scoped_to_each_workload(self):
        values = deepcopy(VALUES)
        identity = values["identity"]["authentik"]
        identity["applicationRegistrationGuardEnabled"] = True
        identity["reconciler"] = {"enabled": True}
        workloads = {
            "platform-authentik-bootstrap": identity["bootstrap"],
            "platform-authentik-reconciler": identity["reconciler"],
            "platform-atlas": values["atlas"],
        }
        for index, config in enumerate(workloads.values(), 1):
            config["apiEndpoints"] = [
                {"address": f"192.0.2.{index}", "port": 440 + index},
                {"address": f"2001:db8::{index}", "port": 6440 + index},
            ]
        policies = {
            item["metadata"]["name"]: item["spec"]["egress"]
            for item in self.render(values, all_resources=True)
            if item["kind"] == "NetworkPolicy" and item["metadata"]["name"] in workloads
        }
        for index, (name, config) in enumerate(workloads.items(), 1):
            with self.subTest(workload=name):
                destinations = [
                    (rule["to"][0]["ipBlock"]["cidr"], rule["ports"][0]["port"])
                    for rule in policies[name]
                    if "ipBlock" in rule["to"][0]
                ]
                self.assertEqual(
                    destinations,
                    [
                        (f"192.0.2.{index}/32", 440 + index),
                        (f"2001:db8::{index}/128", 6440 + index),
                    ],
                )
                endpoints = config.pop("apiEndpoints")
                self.assertIn("discovery", self.render(values, valid=False))
                config["apiEndpoints"] = endpoints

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
            "atlas.useManagedImage",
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

    def test_managed_image_and_pull_secret_on_upgrade(self):
        values = deepcopy(VALUES)
        del values["atlas"]["image"]
        values["atlas"]["useManagedImage"] = True
        items = {d["kind"]: d for d in self.render(values, "--is-upgrade")}
        pod = items["Deployment"]["spec"]["template"]["spec"]
        self.assertRegex(
            pod["containers"][0]["image"],
            r"^ghcr\.io/hehmde-lab/home-platform/atlas@sha256:[a-f0-9]{64}$",
        )
        self.assertEqual(pod["imagePullSecrets"], [{"name": "ghcr-pull"}])
        self.assertIn("Ingress", items)
        self.assertEqual(self.render(values, "--set", "atlas.enabled=false"), [])
        self.assertIn(
            "pinned by digest",
            self.render(values, "--set", "atlas.managedImage=latest", valid=False),
        )

    def test_managed_setup_preserves_image_credentials_and_routing_overrides(self):
        values = deepcopy(VALUES)
        values["atlas"].update(useManagedImage=True, routing="disabled")
        values["platform"] = {"imagePullSecrets": [{"name": "existing"}]}
        items = {d["kind"]: d for d in self.render(values)}
        pod = items["Deployment"]["spec"]["template"]["spec"]
        self.assertEqual(pod["containers"][0]["image"], IMAGE)
        self.assertEqual(pod["imagePullSecrets"], [{"name": "existing"}])
        self.assertNotIn("Ingress", items)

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
