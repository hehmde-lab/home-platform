import pathlib
import subprocess
import unittest
from copy import deepcopy

import yaml

CHART = pathlib.Path(__file__).resolve().parents[1] / "helm" / "home-platform"
HOST = "platform-gateway.example.ts.net"
IMAGE = "ghcr.io/hehmde-lab/home-platform/atlas@sha256:" + "a" * 64
LATEST = "ghcr.io/hehmde-lab/home-platform/atlas:latest"
RESOLVED = "ghcr.io/hehmde-lab/home-platform/atlas@sha256:" + "b" * 64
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
            ("atlas.image=" + LATEST, "pinned by digest"),
            (
                "atlas.image=,atlas.useManagedImage=true,atlas.managedImage=ghcr.io/other/atlas:latest",
                "pinned by digest",
            ),
            ("atlas.resolvedImage=" + LATEST, "atlas.resolvedImage"),
            (
                "atlas.resolvedImage=" + IMAGE.replace("hehmde-lab", "other"),
                "atlas.resolvedImage",
            ),
            ("atlas.resolvedImage=true", "atlas.resolvedImage"),
            ("atlas.resolvedIconImage=" + LATEST, "atlas.resolvedIconImage"),
            ("atlas.namespaces=null", "nonempty list"),
            ("atlas.namespaces={*,other}", "wildcard"),
            ("atlas.namespaces={invalid.name}", "invalid Atlas namespace"),
            ("atlas.namespaces={platform,123}", "invalid Atlas namespace"),
            ("atlas.namespaces=true", "nonempty list"),
        ]:
            with self.subTest(setting=setting):
                self.assertIn(
                    message, self.render(VALUES, "--set", setting, valid=False)
                )

    def test_bootstrap_launch_url_tracks_the_protected_route(self):
        for settings, routed in [
            ("atlas.routing=auto", True),
            ("atlas.routing=enabled", True),
            ("atlas.image=,atlas.useManagedImage=true", True),
            ("atlas.routing=disabled", False),
            ("atlas.enabled=false", False),
            ("atlas.image=", False),
            ("authorization.enabled=false", False),
        ]:
            with self.subTest(settings=settings):
                docs = self.render(VALUES, "--set", settings, all_resources=True)
                bootstrap = next(
                    d
                    for d in docs
                    if d["kind"] == "Job"
                    and d["metadata"]["name"].startswith(
                        "platform-authentik-bootstrap-"
                    )
                )
                container = bootstrap["spec"]["template"]["spec"]["containers"][0]
                self.assertEqual(
                    container["command"], ["python3", "/bootstrap/atlas-bootstrap.py"]
                )
                env = {e["name"]: e.get("value") for e in container["env"]}
                self.assertEqual(
                    env["ATLAS_LAUNCH_URL"], f"https://{HOST}/atlas/" if routed else ""
                )
                self.assertEqual(
                    any(
                        d["kind"] == "Ingress"
                        and d["metadata"]["name"] == "platform-atlas"
                        for d in docs
                    ),
                    routed,
                )

    def test_icon_route_matches_bootstrap_for_managed_latest_or_explicit_opt_in(self):
        chart = yaml.safe_load((CHART / "Chart.yaml").read_text())
        path = "/atlas/.well-known/app-icon.png"
        self.assertNotIn(
            "home-platform.hehmde.dev/atlas-icon-image", chart.get("annotations", {})
        )
        managed = "atlas.image=,atlas.useManagedImage=true"
        resolved = managed + ",atlas.resolvedImage=" + RESOLVED
        confirmed = resolved + ",atlas.resolvedIconImage=" + RESOLVED
        legacy = "ghcr.io/hehmde-lab/home-platform/atlas@sha256:a114ed6db6544477e2be13ece33c612261d6ef6fd6c41984737ea3db73d4f007"
        for setting, enabled in [
            (managed, True),
            (resolved, False),
            (confirmed, True),
            (resolved + ",atlas.resolvedIconImage=" + IMAGE, False),
            (
                managed
                + ",atlas.manualRunsEnabled=false,atlas.resolvedImage="
                + legacy,
                False,
            ),
            ("atlas.image=" + IMAGE, False),
            (confirmed + ",atlas.image=" + IMAGE, False),
            (managed + ",atlas.managedImage=" + IMAGE, False),
            (confirmed + ",atlas.managedImage=" + IMAGE, False),
            ("atlas.customImageIconEnabled=true", True),
            (managed + ",atlas.routing=disabled", False),
            (managed + ",authorization.enabled=false", False),
            (managed + ",atlas.enabled=false", False),
        ]:
            with self.subTest(setting=setting):
                docs = self.render(VALUES, "--set", setting, all_resources=True)
                icons = {
                    d["kind"]: d
                    for d in docs
                    if d["metadata"]["name"] == "platform-app-icon"
                }
                job = next(
                    d["spec"]["template"]["spec"]["containers"][0]
                    for d in docs
                    if d["kind"] == "Job"
                    and d["metadata"]["name"].startswith(
                        "platform-authentik-bootstrap-"
                    )
                )
                env = {e["name"]: e.get("value") for e in job["env"]}
                self.assertEqual(env["ATLAS_ICON_ENABLED"], str(enabled).lower())
                if not enabled:
                    self.assertEqual(icons, {})
                    continue
                self.assertEqual(set(icons), {"Ingress", "Middleware"})
                self.assertEqual(
                    icons["Middleware"]["spec"]["headers"]["customRequestHeaders"],
                    {
                        "X-Authentik-Uid": "",
                        "Cookie": "",
                        "Authorization": "",
                        "Proxy-Authorization": "",
                    },
                )
                ingress = icons["Ingress"]["spec"]
                self.assertEqual(ingress["ingressClassName"], "traefik")
                (rule,) = ingress["rules"]
                self.assertEqual(rule["host"], HOST)
                (route,) = rule["http"]["paths"]
                self.assertEqual(route["path"], path)
                self.assertEqual(route["pathType"], "Exact")
                self.assertEqual(
                    route["backend"]["service"],
                    {"name": "platform-atlas", "port": {"number": 8080}},
                )
                deployment = next(
                    d["metadata"]
                    for d in docs
                    if d["kind"] == "Deployment"
                    and d["metadata"]["name"] == "platform-atlas"
                )
                self.assertEqual(
                    deployment["annotations"]["home-platform.hehmde.dev/app-icon-path"],
                    path,
                )
                router = "traefik.ingress.kubernetes.io/router."
                annotations = icons["Ingress"]["metadata"]["annotations"]
                self.assertEqual(annotations[router + "priority"], "11000")
                self.assertEqual(
                    annotations[router + "middlewares"],
                    "platform-platform-app-icon@kubernetescrd",
                )

    def test_strict_boolean_values(self):
        for key in [
            "atlas.enabled",
            "atlas.metricsEnabled",
            "atlas.manualRunsEnabled",
            "atlas.customImageIconEnabled",
            "atlas.useManagedImage",
            "atlas.discoverAllByDefault",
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

    def test_metrics_admission_exception(self):
        for settings, enabled in [
            ("atlas.metricsEnabled=false", False),
            ("atlas.enabled=false", False),
            ("atlas.enabled=true", True),
        ]:
            docs = self.render(VALUES, "--set", settings, all_resources=True)
            policy = next(
                d["spec"]
                for d in docs
                if d["kind"] == "ValidatingAdmissionPolicy"
                and d["metadata"]["name"] == "platform-protect-workloads"
            )
            conditions = {c["name"]: c["expression"] for c in policy["matchConditions"]}
            self.assertEqual("except-atlas-host-snapshot" in conditions, enabled)
            if enabled:
                exception = conditions["except-atlas-host-snapshot"]
                self.assertTrue(exception.startswith("!("))
                self.assertNotIn("||", exception)
                for required in [
                    "request.operation == 'UPDATE'",
                    "request.namespace == 'platform'",
                    "request.resource.group == ''",
                    "request.resource.resource == 'configmaps'",
                    "request.name == 'atlas-host-metrics'",
                    "request.userInfo.username == 'system:serviceaccount:platform:atlas-host-publisher'",
                    "size(object.data) == 1",
                    "'snapshot.json' in object.data",
                    "!has(object.binaryData)",
                    "!has(object.immutable)",
                    "object.metadata.labels == oldObject.metadata.labels",
                    "object.metadata.annotations == oldObject.metadata.annotations",
                    "!has(object.metadata.finalizers)",
                    "!has(object.metadata.ownerReferences)",
                ]:
                    self.assertIn(required, exception)

    def test_metrics_default_scope_and_opt_out(self):
        baseline = self.render(VALUES, "--set", "atlas.metricsEnabled=false")
        self.assertFalse(any("atlas-host-" in d["metadata"]["name"] for d in baseline))
        self.assertNotIn("ATLAS_METRICS", str(baseline))
        base = next(d["rules"] for d in baseline if d["kind"] == "Role")
        for namespaces, manual, expected in [
            ("{demo,app}", "false", {"demo", "app"}),
            ("{*}", "true", {None}),
        ]:
            docs = self.render(
                VALUES,
                "--set",
                f"atlas.namespaces={namespaces},atlas.manualRunsEnabled={manual}",
            )
            resources = {
                (d["kind"], d["metadata"]["name"]): d
                for d in docs
                if d["metadata"].get("namespace") == "platform"
            }
            pod = resources["Deployment", "platform-atlas"]["spec"]["template"]["spec"]
            env = {e["name"]: e.get("value") for e in pod["containers"][0]["env"]}
            self.assertEqual(env["ATLAS_METRICS"], "true")
            self.assertEqual(env["ATLAS_METRICS_NAMESPACE"], "platform")
            roles = [
                d
                for d in docs
                if d["kind"] in ("Role", "ClusterRole")
                and d["metadata"]["name"] == "platform-atlas"
            ]
            self.assertEqual({r["metadata"].get("namespace") for r in roles}, expected)
            for role in roles:
                self.assertEqual(
                    role["rules"],
                    base
                    + [
                        {
                            "apiGroups": [group],
                            "resources": [resource],
                            "verbs": ["list"],
                        }
                        for group, resource in [
                            ("", "pods"),
                            ("apps", "replicasets"),
                            ("metrics.k8s.io", "pods"),
                        ]
                    ],
                )
            self.assertIn(("ConfigMap", "atlas-host-metrics"), resources)
            self.assertFalse(
                resources["ServiceAccount", "atlas-host-publisher"][
                    "automountServiceAccountToken"
                ]
            )
            for name, account, verb in [
                ("atlas-host-publisher", "atlas-host-publisher", "patch"),
                ("atlas-host-reader", pod["serviceAccountName"], "get"),
            ]:
                self.assertEqual(
                    resources["Role", name]["rules"],
                    [
                        {
                            "apiGroups": [""],
                            "resources": ["configmaps"],
                            "resourceNames": ["atlas-host-metrics"],
                            "verbs": [verb],
                        }
                    ],
                )
                binding = resources["RoleBinding", name]
                self.assertEqual(binding["roleRef"]["name"], name)
                self.assertEqual(
                    binding["subjects"],
                    [
                        {
                            "kind": "ServiceAccount",
                            "namespace": "platform",
                            "name": account,
                        }
                    ],
                )

    def test_no_install_without_image_or_when_disabled(self):
        for setting in ["atlas.enabled=false", "atlas.image="]:
            self.assertEqual(self.render(VALUES, "--set", setting), [])

    def test_managed_image_and_pull_secret_on_upgrade(self):
        values = deepcopy(VALUES)
        del values["atlas"]["image"]
        values["atlas"]["useManagedImage"] = True
        items = {d["kind"]: d for d in self.render(values, "--is-upgrade")}
        template = items["Deployment"]["spec"]["template"]
        pod = template["spec"]
        self.assertEqual(pod["containers"][0]["image"], LATEST)
        self.assertEqual(pod["containers"][0]["imagePullPolicy"], "Always")
        self.assertRegex(
            template["metadata"]["annotations"][
                "home-platform.hehmde.dev/atlas-revision"
            ],
            r"^[1-9][0-9]*$",
        )
        self.assertEqual(pod["imagePullSecrets"], [{"name": "ghcr-pull"}])
        self.assertIn(
            {"name": "ATLAS_METRICS", "value": "true"}, pod["containers"][0]["env"]
        )
        disabled = self.render(
            values, "--is-upgrade", "--set", "atlas.metricsEnabled=false"
        )
        self.assertNotIn("ATLAS_METRICS", str(disabled))
        self.assertNotIn("atlas-host-", str(disabled))
        self.assertEqual(
            next(
                e["value"]
                for e in pod["containers"][0]["env"]
                if e["name"] == "ATLAS_NAMESPACES"
            ),
            "platform",
        )
        self.assertIn("Role", items)
        self.assertNotIn("ClusterRole", items)
        self.assertIn("Ingress", items)
        self.assertEqual(self.render(values, "--set", "atlas.enabled=false"), [])
        self.assertIn(
            "pinned by digest",
            self.render(values, "--set", "atlas.managedImage=latest", valid=False),
        )

    def test_digest_pins_override_setup_resolution_without_revision_rollout(self):
        for image, managed, expected in [
            ("", LATEST, RESOLVED),
            ("", IMAGE, IMAGE),
            (IMAGE, LATEST, IMAGE),
            (IMAGE, RESOLVED, IMAGE),
        ]:
            with self.subTest(image=image, managed=managed):
                values = deepcopy(VALUES)
                values["atlas"].update(
                    image=image,
                    useManagedImage=True,
                    managedImage=managed,
                    resolvedImage=RESOLVED,
                )
                docs = self.render(values, "--is-upgrade")
                deployment = next(d for d in docs if d["kind"] == "Deployment")
                template = deployment["spec"]["template"]
                (container,) = template["spec"]["containers"]
                self.assertEqual(container["image"], expected)
                self.assertEqual(container["imagePullPolicy"], "IfNotPresent")
                self.assertNotIn(
                    "home-platform.hehmde.dev/atlas-revision",
                    template["metadata"].get("annotations", {}),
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

    def test_managed_discovery_upgrades_only_the_inherited_scope(self):
        # --reset-then-reuse-values carries operator overrides, not the old
        # 0.32.1 chart's default [platform], into the new chart.
        for override, expected in [
            (None, "*"),
            (["platform"], "platform"),
            (["platform", "example"], "platform,example"),
        ]:
            with self.subTest(override=override):
                values = deepcopy(VALUES)
                del values["atlas"]["image"]
                if override is not None:
                    values["atlas"]["namespaces"] = override
                docs = self.render(
                    values,
                    "--is-upgrade",
                    "--set",
                    "atlas.useManagedImage=true,atlas.discoverAllByDefault=true",
                )
                deployment = next(d for d in docs if d["kind"] == "Deployment")
                env = deployment["spec"]["template"]["spec"]["containers"][0]["env"]
                self.assertEqual(
                    next(e["value"] for e in env if e["name"] == "ATLAS_NAMESPACES"),
                    expected,
                )
                if override is None:
                    global_docs = self.render(VALUES, "--set", "atlas.namespaces={*}")
                    for kind in ("ClusterRole", "ClusterRoleBinding"):
                        self.assertEqual(
                            [d for d in docs if d["kind"] == kind],
                            [d for d in global_docs if d["kind"] == kind],
                        )
                else:
                    self.assertFalse(any(d["kind"].startswith("Cluster") for d in docs))
                    for kind in ("Role", "RoleBinding"):
                        self.assertEqual(
                            {
                                d["metadata"]["namespace"]
                                for d in docs
                                if d["kind"] == kind
                            },
                            set(override),
                        )

    def test_empty_managed_scope_never_grants_cluster_access(self):
        values = deepcopy(VALUES)
        values["atlas"].update(discoverAllByDefault=True, namespaces=[])
        self.assertIn("nonempty list", self.render(values, valid=False))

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

    def test_manual_runs_reject_viewer_only_and_split_runner_pins(self):
        values = deepcopy(VALUES)
        values["atlas"].update(useManagedImage=True, manualRunsEnabled=True, image="")
        for digest in (
            "a114ed6db6544477e2be13ece33c612261d6ef6fd6c41984737ea3db73d4f007",
            "bd85e7cb048a92fd10ecb9f7ba0647b843829262dc98a00fff4e85c8f3d6a830",
        ):
            with self.subTest(digest=digest):
                values["atlas"]["image"] = (
                    "ghcr.io/hehmde-lab/home-platform/atlas@sha256:" + digest
                )
                self.assertIn(
                    "single-service Atlas image", self.render(values, valid=False)
                )
                self.render(values, "--set", "atlas.manualRunsEnabled=false")
                self.render(values, "--set", "atlas.routing=disabled")
                self.assertIn(
                    "single-service Atlas image",
                    self.render(
                        values,
                        "--set",
                        "atlas.image=,atlas.resolvedImage=" + values["atlas"]["image"],
                        valid=False,
                    ),
                )

    def test_manual_runs_use_one_protected_atlas_service_on_upgrade(self):
        managed = yaml.safe_load((CHART / "values.yaml").read_text())["atlas"]
        for scope, binding_kind in [
            ("example", "RoleBinding"),
            ("*", "ClusterRoleBinding"),
        ]:
            with self.subTest(scope=scope):
                values = deepcopy(VALUES)
                values["atlas"].update(
                    useManagedImage=True,
                    image="",
                    manualRunsEnabled=True,
                    namespaces=[scope],
                )
                docs = self.render(values, "--is-upgrade")
                items = {
                    d["kind"]: d
                    for d in docs
                    if d["metadata"]["name"] == "platform-atlas"
                }
                for kind in ["Deployment", "Service", "NetworkPolicy", "Ingress"]:
                    self.assertEqual(
                        [d["metadata"]["name"] for d in docs if d["kind"] == kind],
                        ["platform-atlas"],
                    )
                account = "platform-atlas-runner"
                self.assertCountEqual(
                    [
                        d["metadata"]["name"]
                        for d in docs
                        if d["kind"] == "ServiceAccount"
                    ],
                    [account, "atlas-host-publisher"],
                )
                self.assertEqual(
                    items[binding_kind]["subjects"],
                    [
                        {
                            "kind": "ServiceAccount",
                            "namespace": "platform",
                            "name": account,
                        }
                    ],
                )
                self.assertTrue(
                    all(
                        rule["verbs"] == ["list"]
                        for rule in items[binding_kind.removesuffix("Binding")]["rules"]
                    )
                )
                pod = items["Deployment"]["spec"]["template"]["spec"]
                self.assertEqual(pod["serviceAccountName"], account)
                (container,) = pod["containers"]
                self.assertNotIn("args", container)
                self.assertEqual(container["image"], managed["managedImage"])
                env = {e["name"]: e for e in container["env"]}
                self.assertEqual(env["ATLAS_ORIGIN"]["value"], f"https://{HOST}")
                self.assertEqual(env["ATLAS_NAMESPACES"]["value"], scope)
                self.assertEqual(env["ATLAS_MANUAL_RUNS"]["value"], "true")
                self.assertEqual(
                    env["ATLAS_ADMIN_UID"]["valueFrom"]["configMapKeyRef"],
                    {"name": "platform-bootstrap", "key": "administratorSubject"},
                )
                self.assertEqual(
                    items["NetworkPolicy"]["spec"]["podSelector"]["matchLabels"],
                    {"app": "platform-atlas"},
                )
                self.assertEqual(
                    items["Service"]["spec"]["selector"], {"app": "platform-atlas"}
                )
                route = items["Ingress"]
                self.assertIn(
                    "platform-atlas-auth@kubernetescrd",
                    route["metadata"]["annotations"][
                        "traefik.ingress.kubernetes.io/router.middlewares"
                    ],
                )
                paths = route["spec"]["rules"][0]["http"]["paths"]
                self.assertEqual(
                    [(path["path"], path["pathType"]) for path in paths],
                    [("/atlas", "Exact"), ("/atlas/", "Prefix")],
                )
                for path in paths:
                    self.assertEqual(
                        path["backend"]["service"]["name"], "platform-atlas"
                    )

    def test_disabled_manual_runs_withdraw_the_execution_identity(self):
        for settings in [
            "atlas.manualRunsEnabled=false",
            "atlas.manualRunsEnabled=true,atlas.routing=disabled",
            "atlas.manualRunsEnabled=true,authorization.enabled=false",
        ]:
            with self.subTest(settings=settings):
                docs = self.render(VALUES, "--is-upgrade", "--set", settings)
                self.assertNotIn("platform-atlas-runner", str(docs))
                items = {
                    d["kind"]: d
                    for d in docs
                    if d["metadata"]["name"] == "platform-atlas"
                }
                pod = items["Deployment"]["spec"]["template"]["spec"]
                self.assertEqual(pod["serviceAccountName"], "platform-atlas")
                self.assertEqual(
                    items["RoleBinding"]["subjects"][0]["name"], "platform-atlas"
                )
                names = {e["name"] for e in pod["containers"][0]["env"]}
                self.assertFalse({"ATLAS_MANUAL_RUNS", "ATLAS_ORIGIN"} & names)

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
            docs = self.render(
                VALUES, "--set", "atlas.metricsEnabled=false,atlas.namespaces=" + names
            )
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
                        "apiGroups": ["batch"],
                        "resources": ["cronjobs", "jobs"],
                        "verbs": ["list"],
                    },
                    {
                        "apiGroups": ["networking.k8s.io"],
                        "resources": ["ingresses", "networkpolicies"],
                        "verbs": ["list"],
                    },
                ],
            )
