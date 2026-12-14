import copy
import pathlib
import shutil
import subprocess
import tempfile
import unittest

import yaml


CHART = pathlib.Path(__file__).resolve().parents[1] / "helm" / "home-platform"
FIXTURE = pathlib.Path(__file__).resolve().parent / "gateway-neutral-values.yaml"


class AuthentikWorkloadTest(unittest.TestCase):
    def test_registration_guard_is_independent_and_slot_fails_closed(self):
        args = [
            "helm",
            "template",
            "platform",
            str(CHART),
            "--namespace",
            "platform",
            "--set",
            "identity.authentik.enabled=true",
            "--set",
            "identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net",
        ]

        def render(extra):
            return subprocess.run(args + extra, capture_output=True, text=True)

        enabled = render(
            ["--set", "identity.authentik.applicationRegistrationGuardEnabled=true"]
        )
        self.assertEqual(enabled.returncode, 0, enabled.stderr)
        resources = [x for x in yaml.safe_load_all(enabled.stdout) if x]
        policy = next(
            x
            for x in resources
            if x["kind"] == "ValidatingAdmissionPolicy"
            and x["metadata"]["name"] == "platform-protect-application-registration"
        )
        self.assertEqual(policy["spec"]["failurePolicy"], "Fail")
        self.assertEqual(
            policy["spec"]["validations"][0]["expression"],
            "request.userInfo.groups.exists(g, g == 'system:masters')",
        )
        self.assertEqual(
            policy["spec"]["matchConstraints"]["resourceRules"][0]["operations"],
            ["CREATE", "UPDATE", "DELETE"],
        )
        self.assertIn(
            "object.metadata.name.matches('^platform-application-registration(-[0-9]+)?$'",
            policy["spec"]["matchConditions"][0]["expression"],
        )
        binding = next(
            x
            for x in resources
            if x["kind"] == "ValidatingAdmissionPolicyBinding"
            and x["metadata"]["name"] == "platform-protect-application-registration"
        )
        self.assertEqual(binding["spec"]["validationActions"], ["Deny"])
        worker = next(
            x
            for x in resources
            if x["kind"] == "Deployment"
            and x["metadata"]["name"] == "platform-authentik-worker"
        )
        sources = worker["spec"]["template"]["spec"]["volumes"][0]["projected"][
            "sources"
        ]
        self.assertFalse(
            any(
                s["configMap"]["name"] == "platform-application-registration"
                for s in sources
            )
        )
        no_guard = render(
            ["--set", "identity.authentik.applicationRegistrationSlotEnabled=true"]
        )
        self.assertNotEqual(no_guard.returncode, 0)
        self.assertIn("guard must be enabled before the slot", no_guard.stderr)
        no_installed_guard = render(
            [
                "--set",
                "identity.authentik.applicationRegistrationGuardEnabled=true",
                "--set",
                "identity.authentik.applicationRegistrationSlotEnabled=true",
            ]
        )
        self.assertNotEqual(no_installed_guard.returncode, 0)
        self.assertIn(
            "guard must be installed before the slot", no_installed_guard.stderr
        )
        for override in (
            "identity.authentik.applicationBlueprint=old",
            "identity.authentik.applicationBlueprintConfigMap=old",
        ):
            conflict = render(
                [
                    "--set",
                    "identity.authentik.applicationRegistrationSlotEnabled=true",
                    "--set",
                    override,
                ]
            )
            self.assertNotEqual(conflict.returncode, 0)
            self.assertIn(
                "cannot be combined with legacy blueprint options", conflict.stderr
            )

    def test_registration_slot_mount_requires_real_guard_and_safe_initial_state(self):
        guard_args = [
            "helm",
            "template",
            "platform",
            str(CHART),
            "-n",
            "platform",
            "--set",
            "identity.authentik.enabled=true",
            "--set",
            "identity.authentik.applicationRegistrationGuardEnabled=true",
            "--set",
            "identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net",
        ]
        rendered = subprocess.run(
            guard_args, capture_output=True, text=True, check=True
        )
        resources = [r for r in yaml.safe_load_all(rendered.stdout) if r]
        policy = next(
            r
            for r in resources
            if r["kind"] == "ValidatingAdmissionPolicy"
            and r["metadata"]["name"] == "platform-protect-application-registration"
        )
        binding = next(
            r
            for r in resources
            if r["kind"] == "ValidatingAdmissionPolicyBinding"
            and r["metadata"]["name"] == "platform-protect-application-registration"
        )
        for resource in (policy, binding):
            resource["metadata"]["annotations"] = {
                "meta.helm.sh/release-name": "platform",
                "meta.helm.sh/release-namespace": "platform",
            }
        policy["spec"]["matchConstraints"].update(
            {"matchPolicy": "Equivalent", "namespaceSelector": {}, "objectSelector": {}}
        )
        policy["spec"]["matchConstraints"]["resourceRules"][0]["scope"] = "*"
        with tempfile.TemporaryDirectory() as directory:
            chart = pathlib.Path(directory) / "chart"
            shutil.copytree(CHART, chart)
            template = chart / "templates/identity-authentik.yaml"
            text = template.read_text(encoding="utf-8")
            substitutions = {
                'lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicy" "" "platform-protect-application-registration"': 'index .Values "testGuard"',
                'lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicyBinding" "" "platform-protect-application-registration"': 'index .Values "testBinding"',
                'lookup "v1" "ConfigMap" "platform" ""': 'index .Values "testExisting"',
                'lookup "apps/v1" "Deployment" "platform" "platform-authentik-worker"': 'index .Values "testWorker"',
            }
            for old, new in substitutions.items():
                self.assertIn(old, text)
                text = text.replace(old, new)
            template.write_text(text, encoding="utf-8")
            values = pathlib.Path(directory) / "test.yaml"

            def render(
                guard=policy,
                guard_binding=binding,
                existing=None,
                worker=None,
                capacity=8,
                migration=False,
            ):
                data = {
                    "testGuard": guard,
                    "testBinding": guard_binding,
                    "testExisting": {"items": [existing] if existing else []},
                    "identity": {
                        "authentik": {
                            "registrationCapacity": capacity,
                            "registrationGuardUpgrade": migration,
                        }
                    },
                    "testWorker": worker,
                }
                values.write_text(yaml.safe_dump(data), encoding="utf-8")
                return subprocess.run(
                    [
                        "helm",
                        "template",
                        "platform",
                        str(chart),
                        "-n",
                        "platform",
                        "-f",
                        str(values),
                        "--set",
                        "identity.authentik.enabled=true",
                        "--set",
                        "identity.authentik.applicationRegistrationGuardEnabled=true",
                        "--set",
                        "identity.authentik.applicationRegistrationSlotEnabled=true",
                        "--set",
                        "identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net",
                    ],
                    capture_output=True,
                    text=True,
                )

            result = render()
            self.assertEqual(result.returncode, 0, result.stderr)
            output = [r for r in yaml.safe_load_all(result.stdout) if r]
            worker_rendered = next(
                r
                for r in output
                if r["kind"] == "Deployment"
                and r["metadata"]["name"] == "platform-authentik-worker"
            )
            sources = worker_rendered["spec"]["template"]["spec"]["volumes"][0][
                "projected"
            ]["sources"]
            self.assertEqual(
                sources[1]["configMap"]["name"], "platform-application-registration"
            )
            self.assertTrue(sources[1]["configMap"]["optional"])
            self.assertEqual(len(sources), 9)
            self.assertEqual(
                sources[2]["configMap"],
                {
                    "name": "platform-application-registration-1",
                    "optional": True,
                    "items": [
                        {
                            "key": "application.yaml",
                            "path": "application-registered-1.yaml",
                        }
                    ],
                },
            )
            self.assertIn(
                "preexists before protected mount",
                render(
                    existing={
                        "metadata": {"name": "platform-application-registration-1"}
                    }
                ).stderr,
            )
            preexisting = {"metadata": {"name": "platform-application-registration"}}
            self.assertIn(
                "preexists before protected mount", render(existing=preexisting).stderr
            )
            self.assertEqual(
                render(existing=preexisting, worker=worker_rendered).returncode, 0
            )
            old = copy.deepcopy(policy)
            old["spec"]["matchConditions"][0] = {
                "name": "fixed-registration-slot",
                "expression": "request.namespace == 'platform' && ((request.operation == 'CREATE' && has(object.metadata.name) && object.metadata.name == 'platform-application-registration') || (request.operation != 'CREATE' && request.name == 'platform-application-registration'))",
            }
            self.assertNotEqual(render(guard=old).returncode, 0)
            transition = render(
                guard=old, migration=True, existing=preexisting, worker=worker_rendered
            )
            self.assertEqual(transition.returncode, 0, transition.stderr)
            self.assertIn("protected-registration-slots", transition.stdout)
            self.assertNotIn("application-registered-1.yaml", transition.stdout)
            occupied = {"metadata": {"name": "platform-application-registration-1"}}
            shrink = render(existing=occupied, worker=worker_rendered, capacity=1)
            self.assertIn("would exclude", shrink.stderr)
            expanded = render(existing=occupied, worker=worker_rendered, capacity=10)
            self.assertEqual(expanded.returncode, 0, expanded.stderr)
            self.assertIn("application-registered-9.yaml", expanded.stdout)
            bad = copy.deepcopy(policy)
            bad["spec"]["validations"][0]["expression"] = "true"
            self.assertNotEqual(render(guard=bad).returncode, 0)
            bad = copy.deepcopy(policy)
            bad["spec"]["matchConstraints"]["resourceRules"][0]["operations"] = [
                "CREATE"
            ]
            self.assertNotEqual(render(guard=bad).returncode, 0)
            bad = copy.deepcopy(policy)
            bad["spec"]["matchConstraints"]["resourceRules"][0]["resourceNames"] = [
                "unrelated"
            ]
            self.assertNotEqual(render(guard=bad).returncode, 0)
            bad_binding = copy.deepcopy(binding)
            bad_binding["spec"]["matchResources"] = {
                "namespaceSelector": {"matchLabels": {"skip": "yes"}}
            }
            self.assertNotEqual(render(guard_binding=bad_binding).returncode, 0)

    def test_inline_blueprint_preserves_tags_and_rejects_conflicts(self):
        args = [
            "helm",
            "template",
            "platform",
            str(CHART),
            "--namespace",
            "platform",
            "--set",
            "identity.authentik.enabled=true",
            "--set",
            "identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net",
        ]
        payload = 'version: 1\nentries:\n  - ref: !Find [example, [name, value]]\n  - ref: !KeyOf example\n  - literal: "{{ must-not-evaluate }}"\n'
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "blueprint.yaml"
            path.write_text(payload)
            inline = args + [
                "--set-file",
                f"identity.authentik.applicationBlueprint={path.as_posix()}",
            ]
            result = subprocess.run(inline, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            resources = [item for item in yaml.safe_load_all(result.stdout) if item]
            config = next(
                item
                for item in resources
                if item["kind"] == "ConfigMap"
                and item["metadata"]["name"] == "platform-authentik-blueprint"
            )
            self.assertEqual(config["data"]["application.yaml"], payload.rstrip())
            self.assertIn(
                "not_configured_action: configure", config["data"]["platform-mfa.yaml"]
            )
            conflict = subprocess.run(
                inline
                + [
                    "--set",
                    "identity.authentik.applicationBlueprintConfigMap=external",
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(conflict.returncode, 0)
            self.assertIn("mutually exclusive", conflict.stderr)
            path.write_text("x" * 900001)
            oversized = subprocess.run(inline, capture_output=True, text=True)
            self.assertNotEqual(oversized.returncode, 0)
            self.assertIn("exceeds 900000 bytes", oversized.stderr)
        external = subprocess.run(
            args
            + ["--set", "identity.authentik.applicationBlueprintConfigMap=external"],
            capture_output=True,
            text=True,
            check=True,
        )
        resources = [item for item in yaml.safe_load_all(external.stdout) if item]
        worker = next(
            item
            for item in resources
            if item["kind"] == "Deployment"
            and item["metadata"]["name"] == "platform-authentik-worker"
        )
        sources = worker["spec"]["template"]["spec"]["volumes"][0]["projected"][
            "sources"
        ]
        self.assertEqual(sources[1]["configMap"]["name"], "external")

    def test_optional_workloads_use_retained_storage_and_restricted_credentials(self):
        result = subprocess.run(
            [
                "helm",
                "template",
                "platform",
                str(CHART),
                "--namespace",
                "platform",
                "--set",
                "identity.authentik.enabled=true",
                "--set",
                "identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        resources = [item for item in yaml.safe_load_all(result.stdout) if item]
        resource = lambda kind, name: next(
            r for r in resources if r["kind"] == kind and r["metadata"]["name"] == name
        )
        self.assertEqual(
            resource("PersistentVolume", "platform-postgres-data")["spec"][
                "persistentVolumeReclaimPolicy"
            ],
            "Retain",
        )
        for name in (
            "platform-authentik-server",
            "platform-authentik-worker",
            "postgres",
        ):
            spec = resource("Deployment", name)["spec"]["template"]["spec"]
            self.assertFalse(spec["automountServiceAccountToken"])
            self.assertFalse(
                spec["containers"][0]["securityContext"]["allowPrivilegeEscalation"]
            )
        policy = resource("NetworkPolicy", "postgres-clients")["spec"]
        self.assertEqual(policy["policyTypes"], ["Ingress"])
        self.assertEqual(
            len(
                [
                    r
                    for r in resources
                    if r["kind"] == "Deployment" and r["metadata"]["name"] == "postgres"
                ]
            ),
            1,
        )
        self.assertFalse(
            any(
                r["kind"] == "Ingress" and "authentik" in r["metadata"]["name"]
                for r in resources
            )
        )
        server_pod = resource("Deployment", "platform-authentik-server")["spec"][
            "template"
        ]["spec"]
        self.assertEqual(
            [container["name"] for container in server_pod["containers"]], ["authentik"]
        )
        startup = server_pod["containers"][0]["startupProbe"]
        self.assertEqual(startup["httpGet"]["path"], "/-/health/live/")
        self.assertGreaterEqual(
            startup["periodSeconds"] * startup["failureThreshold"], 600
        )
        self.assertFalse(
            any(
                r["metadata"]["name"]
                in ("platform-authentik-directory", "platform-directory-client")
                for r in resources
            )
        )
        server = resource("NetworkPolicy", "platform-authentik-server")["spec"]
        self.assertFalse(
            any(
                port.get("port") == 8443
                for rule in server["ingress"]
                for port in rule["ports"]
            )
        )
        blueprint = resource("ConfigMap", "platform-authentik-blueprint")["data"][
            "platform-mfa.yaml"
        ]
        self.assertNotIn("gugum", blueprint.lower())
        self.assertIn("not_configured_action: configure", blueprint)

        class BlueprintLoader(yaml.SafeLoader):
            pass

        BlueprintLoader.add_multi_constructor(
            "!",
            lambda loader, tag, node: loader.construct_sequence(node)
            if isinstance(node, yaml.SequenceNode)
            else loader.construct_scalar(node),
        )
        parsed = yaml.load(blueprint, Loader=BlueprintLoader)
        self.assertEqual(parsed["version"], 1)
        mfa = next(
            entry
            for entry in parsed["entries"]
            if entry["model"]
            == "authentik_stages_authenticator_validate.authenticatorvalidatestage"
        )
        self.assertEqual(mfa["attrs"]["not_configured_action"], "configure")
        self.assertEqual(
            mfa["attrs"]["configuration_stages"][0][1][1],
            "default-authenticator-totp-setup",
        )
        server_env = resource("Deployment", "platform-authentik-server")["spec"][
            "template"
        ]["spec"]["containers"][0]["env"]
        self.assertFalse(
            any(item["name"].startswith("AUTHENTIK_BOOTSTRAP_") for item in server_env)
        )
        worker = resource("Deployment", "platform-authentik-worker")["spec"][
            "template"
        ]["spec"]
        self.assertEqual(
            worker["volumes"][0]["projected"]["sources"][0]["configMap"]["name"],
            "platform-authentik-blueprint",
        )
        env = {item["name"]: item for item in worker["containers"][0]["env"]}
        for name, key in [
            ("AUTHENTIK_BOOTSTRAP_PASSWORD_HASH", "bootstrap-password-hash"),
            ("AUTHENTIK_BOOTSTRAP_EMAIL", "bootstrap-email"),
        ]:
            self.assertEqual(
                env[name]["valueFrom"]["secretKeyRef"],
                {"name": "platform-authentik", "key": key, "optional": True},
            )
            self.assertNotIn("value", env[name])

    def test_automated_bootstrap_uses_restricted_identity_and_storage(self):
        result = subprocess.run(
            [
                "helm",
                "template",
                "home-platform",
                str(CHART),
                "--namespace",
                "platform",
                "--set",
                "identity.authentik.enabled=true",
                "--set",
                "identity.authentik.bootstrap.automated=true",
                "--set",
                "identity.authentik.bootstrap.apiEndpoints[0].address=10.43.0.1",
                "--set",
                "identity.authentik.bootstrap.apiEndpoints[0].port=443",
                "--set",
                "identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        resources = [item for item in yaml.safe_load_all(result.stdout) if item]
        resource = lambda kind, name: next(
            r for r in resources if r["kind"] == kind and r["metadata"]["name"] == name
        )
        job = resource("Job", "platform-authentik-bootstrap-1")["spec"]["template"][
            "spec"
        ]
        self.assertEqual(job["serviceAccountName"], "platform-authentik-bootstrap")
        self.assertEqual(job["securityContext"]["runAsUser"], 999)
        network = resource("NetworkPolicy", "platform-authentik-bootstrap")["spec"]
        self.assertEqual(network["policyTypes"], ["Ingress", "Egress"])
        self.assertEqual(network["ingress"], [])
        self.assertEqual(
            network["egress"][2]["to"][0]["ipBlock"]["cidr"], "10.43.0.1/32"
        )
        self.assertFalse(any(v["name"] == "data" for v in job["volumes"]))
        worker = resource("Deployment", "platform-authentik-worker")["spec"][
            "template"
        ]["spec"]["containers"][0]
        env = {entry["name"]: entry for entry in worker["env"]}
        self.assertFalse(
            env["AUTHENTIK_BOOTSTRAP_PASSWORD_HASH"]["valueFrom"]["secretKeyRef"][
                "optional"
            ]
        )
        rules = resource("Role", "platform-authentik-bootstrap")["rules"]
        self.assertEqual(
            next(
                r
                for r in rules
                if r["verbs"] == ["get"] and r["resources"] == ["secrets"]
            )["resourceNames"],
            ["platform-authentik", "platform-authentik-reconciler"],
        )
        policy = resource("ValidatingAdmissionPolicy", "platform-protect-bootstrap")
        self.assertIn(
            "request.operation == 'CREATE'",
            policy["spec"]["validations"][0]["expression"],
        )
        self.assertIn(
            "object.immutable", policy["spec"]["validations"][0]["expression"]
        )
        restrict = resource(
            "ValidatingAdmissionPolicy", "platform-authentik-bootstrap-restrict"
        )
        self.assertIn(
            "object.metadata.name in ['platform-authentik', 'platform-authentik-reconciler']",
            restrict["spec"]["validations"][0]["expression"],
        )
        self.assertIn(
            "platform-authentik-bootstrap",
            resource(
                "ValidatingAdmissionPolicy", "platform-authentik-bootstrap-identity"
            )["spec"]["matchConditions"][0]["expression"],
        )
        code = resource("ConfigMap", "platform-authentik-bootstrap-code")["data"][
            "bootstrap.py"
        ]
        self.assertIn("verify_guards()", code)
        self.assertNotIn("bootstrap-admin-password:", result.stdout)

    def test_automated_bootstrap_requires_known_api_endpoints(self):
        result = subprocess.run(
            [
                "helm",
                "template",
                "home-platform",
                str(CHART),
                "--namespace",
                "platform",
                "--set",
                "identity.authentik.enabled=true",
                "--set",
                "identity.authentik.bootstrap.automated=true",
                "--set",
                "identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net",
            ],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "requires Kubernetes API Service and Endpoints discovery", result.stderr
        )

    def test_gateway_requires_explicit_policy_setup_and_replaces_identity_headers(self):
        args = [
            "helm",
            "template",
            "platform",
            str(CHART),
            "--namespace",
            "platform",
            "-f",
            str(FIXTURE),
            "--set",
            "identity.authentik.enabled=true",
            "--set",
            "authorization.enabled=true",
            "--set",
            "identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net",
            "--set",
            "authorization.domain=platform-gateway.tail1234.ts.net",
            "--set",
            "authorization.authHost=platform-gateway.tail1234.ts.net",
            "--set",
            "authorization.tailscale.enabled=true",
            "--set",
            "authorization.tailscale.httpsIngress=true",
            "--set",
            "authorization.tailscale.isolationAcknowledged=true",
            "--set",
            "authorization.tailscale.isolationManaged=true",
        ]
        denied = subprocess.run(args, capture_output=True, text=True)
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("policyConfigured", denied.stderr)
        rendered = subprocess.run(
            args + ["--set", "identity.authentik.policyConfigured=true"],
            check=True,
            capture_output=True,
            text=True,
        )
        resources = [r for r in yaml.safe_load_all(rendered.stdout) if r]
        self.assertEqual(
            len(
                [
                    r
                    for r in resources
                    if r["kind"] == "ProxyGroup"
                    and r["metadata"]["name"] == "platform-gateway"
                ]
            ),
            1,
        )
        staged = subprocess.run(
            args
            + [
                "--set",
                "identity.authentik.policyConfigured=true",
                "--set",
                "authorization.tailscale.publishIngress=false",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        staged_resources = [r for r in yaml.safe_load_all(staged.stdout) if r]
        self.assertFalse(
            any(
                r["metadata"]["name"] == "platform-tailscale-gateway"
                for r in staged_resources
            )
        )
        self.assertTrue(
            any(
                r["metadata"]["name"] == "platform-authentik-portal"
                for r in staged_resources
            )
        )
        resource = lambda kind, name: next(
            r for r in resources if r["kind"] == kind and r["metadata"]["name"] == name
        )
        forward = resource("Middleware", "platform-forward-auth")["spec"]["forwardAuth"]
        self.assertIn("/outpost.goauthentik.io/auth/traefik", forward["address"])
        self.assertEqual(
            forward["authResponseHeaders"],
            [
                "X-authentik-uid",
                "X-authentik-groups",
                "X-authentik-email",
                "X-authentik-name",
            ],
        )
        cleared = resource("Middleware", "platform-clear-identity")["spec"]["headers"][
            "customRequestHeaders"
        ]
        for header in forward["authResponseHeaders"]:
            self.assertEqual(cleared[header], "")

    def test_bootstrap_guard_probe_exceptions_apply_only_to_exact_dry_runs(self):
        args = [
            "helm",
            "template",
            "home-platform",
            str(CHART),
            "--namespace",
            "platform",
            "--set",
            "identity.authentik.enabled=true",
            "--set",
            "identity.authentik.bootstrap.automated=true",
            "--set",
            "identity.authentik.bootstrap.apiEndpoints[0].address=10.43.0.1",
            "--set",
            "identity.authentik.bootstrap.apiEndpoints[0].port=443",
            "--set",
            "identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net",
            "-f",
            str(FIXTURE),
            "--set",
            "identity.authentik.policyConfigured=true",
            "--set",
            "authorization.enabled=true",
            "--set",
            "authorization.domain=platform-gateway.tail1234.ts.net",
            "--set",
            "authorization.authHost=platform-gateway.tail1234.ts.net",
            "--set",
            "authorization.tailscale.enabled=true",
            "--set",
            "authorization.tailscale.httpsIngress=true",
            "--set",
            "authorization.tailscale.isolationAcknowledged=true",
        ]
        result = subprocess.run(args, check=True, capture_output=True, text=True)
        resources = [r for r in yaml.safe_load_all(result.stdout) if r]
        for policy, probe, resource, name in [
            (
                "platform-protect-credentials",
                "bootstrap-secret-dry-run-probe",
                "secrets",
                "bootstrap-denied-probe",
            ),
            (
                "platform-protect-workloads",
                "bootstrap-identity-dry-run-probe",
                "configmaps",
                "platform-bootstrap",
            ),
        ]:
            obj = next(
                r
                for r in resources
                if r["kind"] == "ValidatingAdmissionPolicy"
                and r["metadata"]["name"] == policy
            )
            expr = next(
                x["expression"]
                for x in obj["spec"]["matchConditions"]
                if x["name"] == probe
            )
            for term in (
                "request.operation == 'CREATE'",
                "request.namespace == 'platform'",
                "request.userInfo.username == 'system:serviceaccount:platform:platform-authentik-bootstrap'",
                "has(request.dryRun)",
                "request.dryRun == true",
                f"request.resource.resource == '{resource}'",
                f"object.metadata.name == '{name}'",
            ):
                self.assertIn(term, expr)
        workload = next(
            r
            for r in resources
            if r["kind"] == "ValidatingAdmissionPolicy"
            and r["metadata"]["name"] == "platform-protect-workloads"
        )
        identity = next(
            r
            for r in resources
            if r["kind"] == "ValidatingAdmissionPolicy"
            and r["metadata"]["name"] == "platform-protect-bootstrap"
        )
        # Real bootstrap identity creation is no broader than the independent
        # immutable identity guard, and is restricted to ConfigMaps.
        allowed = workload["spec"]["validations"][0]["expression"].split(" || ", 1)[1]
        self.assertEqual(
            allowed.replace(" && request.resource.resource == 'configmaps'", ""),
            identity["spec"]["validations"][0]["expression"].split(" || ", 1)[1],
        )


if __name__ == "__main__":
    unittest.main()
