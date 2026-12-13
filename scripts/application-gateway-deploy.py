#!/usr/bin/env python3
"""Stage a trusted application gateway deployment; never handles secret values."""

import argparse
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import yaml

_auth_spec = importlib.util.spec_from_file_location("authentik_gateway", Path(__file__).resolve().parent.parent / "helm/home-platform/files/authentik_gateway.py")
authentik_gateway = importlib.util.module_from_spec(_auth_spec)
_auth_spec.loader.exec_module(authentik_gateway)

NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
ORIGIN = re.compile(r"^https://[a-z0-9]+(?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9]+(?:[a-z0-9-]*[a-z0-9])?)*\.ts\.net$")
KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SENSITIVE_KEY = re.compile(r"(?:PASSWORD|PASSWD|SECRET|TOKEN|PRIVATE.?KEY|ACCESS.?KEY|CREDENTIAL)", re.I)
COMMIT = re.compile(r"^[0-9a-f]{40}$")
SLOT = "platform-application-registration"
POLICY = "platform-protect-application-registration"
MATCH = ("request.namespace == 'platform' && ((request.operation == 'CREATE' && has(object.metadata.name) "
         "&& object.metadata.name == 'platform-application-registration') || (request.operation != 'CREATE' "
         "&& request.name == 'platform-application-registration'))")


class DeploymentError(Exception):
    pass


def run(args, *, parse_json=False, input_data=None):
    """Do not print command output: Helm and kubectl errors can contain sensitive data."""
    try:
        p = subprocess.run(args, input=input_data, capture_output=True, text=True, encoding="utf-8", check=False)
    except (OSError, UnicodeError) as exc:
        raise DeploymentError(f"Unable to start required command: {args[0]}") from exc
    if p.returncode:
        raise DeploymentError(f"{Path(args[0]).name} failed (exit {p.returncode}); inspect the cluster before retrying")
    if parse_json:
        try:
            return json.loads(p.stdout)
        except json.JSONDecodeError as exc:
            raise DeploymentError(f"{Path(args[0]).name} returned invalid JSON") from exc
    return p.stdout


def guard_is_safe(policy, binding, release):
    if not isinstance(policy, dict) or not isinstance(binding, dict):
        return False
    p, b = policy.get("spec", {}), binding.get("spec", {})
    c = p.get("matchConstraints", {})
    validations, conditions, rules = p.get("validations", []), p.get("matchConditions", []), c.get("resourceRules", [])
    owner = {"meta.helm.sh/release-name": release, "meta.helm.sh/release-namespace": "platform"}
    for item in (policy, binding):
        annotations = item.get("metadata", {}).get("annotations", {})
        if any(annotations.get(k) != v for k, v in owner.items()):
            return False
    if (p.get("failurePolicy") != "Fail" or p.get("paramKind") or b.get("paramRef") or b.get("matchResources")
            or b.get("policyName") != POLICY or b.get("validationActions") != ["Deny"]
            or c.get("matchPolicy", "Equivalent") != "Equivalent" or c.get("excludeResourceRules")
            or c.get("namespaceSelector") or c.get("objectSelector")
            or len(validations) != 1 or len(conditions) != 1 or len(rules) != 1):
        return False
    rule = rules[0]
    return (validations[0].get("expression") == "request.userInfo.groups.exists(g, g == 'system:masters')"
            and not validations[0].get("messageExpression") and not validations[0].get("reason")
            and " ".join(conditions[0].get("expression", "").split()) == MATCH
            and rule.get("apiGroups") == [""] and rule.get("apiVersions") == ["v1"]
            and rule.get("operations") == ["CREATE", "UPDATE", "DELETE"]
            and rule.get("resources") == ["configmaps"] and rule.get("scope", "*") == "*" and not rule.get("resourceNames"))


def parse_pairs(items, pattern, label):
    result = {}
    for item in items:
        key, separator, value = item.partition("=")
        if not separator or not pattern.fullmatch(key) or not value or key in result:
            raise DeploymentError(f"invalid or duplicate {label}")
        result[key] = value
    return result


def parse_inputs(args):
    if not NAME.fullmatch(args.release) or not NAME.fullmatch(args.namespace) or not NAME.fullmatch(args.platform_release):
        raise DeploymentError("release and namespace names must be simple DNS labels")
    if not COMMIT.fullmatch(args.chart_commit):
        raise DeploymentError("chart commit must be an exact 40-character lowercase Git SHA")
    if not ORIGIN.fullmatch(args.origin):
        raise DeploymentError("origin must be an exact lowercase HTTPS Tailscale DNS origin")
    if not args.acknowledge_exclusive_writer or not args.confirm_complete_policy_visibility:
        raise DeploymentError("acknowledge exclusive outpost writing and complete policy visibility before deployment")
    if not 15 <= args.import_timeout <= 1800:
        raise DeploymentError("import timeout must be between 15 and 1800 seconds")
    try:
        values = yaml.safe_load(Path(args.values).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise DeploymentError("cannot read application values") from exc
    if not isinstance(values, dict) or not isinstance(values.get("components"), dict) or not values["components"]:
        raise DeploymentError("application values must declare components")
    slug = values.get("nameOverride") or args.release
    if not isinstance(slug, str) or len(slug) > 48 or not NAME.fullmatch(slug):
        raise DeploymentError("application name must be a simple DNS label of at most 48 characters")
    components = values["components"]
    if any(not isinstance(name, str) or not NAME.fullmatch(name) for name in components):
        raise DeploymentError("component names must be simple DNS labels")
    images = parse_pairs(args.image_digest, NAME, "component digest")
    if set(images) != set(components) or any(not DIGEST.fullmatch(value) for value in images.values()):
        raise DeploymentError("provide one sha256 image digest for each declared component")
    config = parse_pairs(args.config, KEY, "application config override")
    if any(SENSITIVE_KEY.search(key) for key in config):
        raise DeploymentError("config overrides must not contain credential keys")
    gateway = values.get("gateway", {})
    if not isinstance(gateway, dict):
        raise DeploymentError("gateway declaration must be a mapping")
    origin_key = gateway.get("originConfigKey", "")
    if origin_key and (not isinstance(origin_key, str) or not KEY.fullmatch(origin_key)):
        raise DeploymentError("gateway.originConfigKey must be a simple config key")
    if origin_key and origin_key in config and config[origin_key] != args.origin:
        raise DeploymentError("the origin config override conflicts with --origin")
    if origin_key:
        config[origin_key] = args.origin
    application_config = values.get("applicationConfig", {})
    if not isinstance(application_config, dict) or not isinstance(application_config.get("data", {}), dict):
        raise DeploymentError("applicationConfig.data must be a mapping")
    effective_config = dict(application_config.get("data", {}))
    effective_config.update(config)
    for value in effective_config.values():
        if not isinstance(value, str) or not value.startswith(("http://", "https://")):
            continue
        try:
            host = urlsplit(value).hostname or ""
        except ValueError as exc:
            raise DeploymentError("application configuration contains an invalid URL") from exc
        if host == "example" or host.endswith(".example") or host in ("example.com", "example.net", "example.org") or host.endswith((".example.com", ".example.net", ".example.org")):
            raise DeploymentError("replace example URL values with the actual application origins")
    return values, images, config


def merge_values(base, overlay):
    """Merge Helm values, where an explicit null removes an inherited key."""
    result = dict(base)
    for key, value in overlay.items():
        if value is None:
            result.pop(key, None)
        elif isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge_values(result[key], value)
        else:
            result[key] = value
    return result


def effective_pull_names(values, namespace_kind):
    registry = values.get("registryPullSecret", {})
    if not isinstance(registry, dict) or not isinstance(registry.get("enabled", False), bool):
        raise DeploymentError("invalid registry pull Secret configuration")
    explicit = values.get("imagePullSecrets") if namespace_kind == "application" else values.get("platform", {}).get("imagePullSecrets")
    if explicit is None:
        explicit = [{"name": registry.get("name")}] if registry.get("enabled", False) else []
    if not isinstance(explicit, list):
        raise DeploymentError("imagePullSecrets must be a list or null")
    names = []
    for entry in explicit:
        if not isinstance(entry, dict) or set(entry) != {"name"} or not isinstance(entry["name"], str):
            raise DeploymentError("invalid image pull Secret reference")
        name = entry["name"]
        if len(name) > 253 or any(len(label) > 63 or not NAME.fullmatch(label) for label in name.split(".")):
            raise DeploymentError("invalid image pull Secret name")
        names.append(name)
    return names


class Operator:
    def __init__(self, args, values, images, config, platform_chart, app_chart, api_token=None):
        self.a, self.values, self.images, self.config = args, values, images, config
        self.platform_chart, self.app_chart = str(platform_chart), str(app_chart)
        self.api_token = api_token
        self.slug = values.get("nameOverride") or args.release
        self.kubectl = ["kubectl", "--kubeconfig", args.kubeconfig, "--context", args.context]
        self.helm = ["helm", "--kubeconfig", args.kubeconfig, "--kube-context", args.context]

    def kube(self, *args, json_result=True):
        output = run(self.kubectl + list(args))
        if not output.strip():
            return None
        if json_result:
            try:
                return json.loads(output)
            except json.JSONDecodeError as exc:
                raise DeploymentError("kubectl returned invalid JSON") from exc
        return output

    def release(self, namespace, name):
        data = run(self.helm + ["list", "-n", namespace, "--all", "--filter", "^" + name + "$", "-o", "json"], parse_json=True)
        found = [item for item in data if item.get("name") == name]
        if len(found) > 1 or (found and found[0].get("status") != "deployed"):
            raise DeploymentError(f"{name} release is not in a deployed state; inspect before retrying")
        return found[0] if found else None

    def release_values(self, namespace, name):
        return run(self.helm + ["get", "values", name, "-n", namespace, "--all", "-o", "json"], parse_json=True)

    def release_user_values(self, namespace, name):
        return run(self.helm + ["get", "values", name, "-n", namespace, "-o", "json"], parse_json=True)

    def obj(self, kind, name, namespace=None):
        cmd = ["get", kind, name, "--ignore-not-found", "-o", "json"]
        if namespace:
            cmd.extend(["-n", namespace])
        return self.kube(*cmd)

    def require_secret(self, namespace, name):
        if not isinstance(name, str) or len(name) > 253 or any(len(label) > 63 or not NAME.fullmatch(label) for label in name.split(".")):
            raise DeploymentError("invalid required Secret name")
        result = self.kube("-n", namespace, "get", "secret", name, "--ignore-not-found", "-o", "name", json_result=False)
        if result is None:
            raise DeploymentError(f"required Secret {namespace}/{name} is absent")

    def preflight_application(self, installed):
        try:
            defaults = yaml.safe_load((Path(self.app_chart) / "values.yaml").read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise DeploymentError("cannot read committed application chart defaults") from exc
        saved = self.release_user_values(self.a.namespace, self.a.release) if installed else {}
        values = merge_values(merge_values(defaults, saved or {}), self.values)
        if values.get("platform", {}).get("namespace", "platform") != "platform":
            raise DeploymentError("the application must use the platform namespace")
        for name in effective_pull_names(values, "application"):
            self.require_secret(self.a.namespace, name)
        infra = values.get("infrastructure", {})
        database = infra.get("database", {}).get("enabled", False)
        media = infra.get("media", {}).get("enabled", False)
        if infra.get("runProvisionJobs", True) and (database or media):
            for name in effective_pull_names(values, "platform"):
                self.require_secret("platform", name)
            if database:
                self.require_secret("platform", values.get("postgres", {}).get("adminSecret", {}).get("name", "platform-postgres-admin"))
            if media:
                self.require_secret("platform", values.get("silo", {}).get("adminSecret", {}).get("name", "platform-silo-admin"))
        if values.get("platformBootstrap", {}).get("enabled", False):
            bootstrap = self.obj("configmap", "platform-bootstrap", "platform")
            subject = bootstrap.get("data", {}).get("administratorSubject", "") if bootstrap else ""
            if not bootstrap or not bootstrap.get("immutable") or not re.fullmatch(r"[0-9a-f]{64}", str(subject)):
                raise DeploymentError("immutable platform administrator configuration is missing or malformed")
        command = self.app_command(False)
        template = self.helm + ["template", self.a.release, self.app_chart, "-n", self.a.namespace, "-f", "-"]
        template += command[command.index("-f"):]
        template += ["--set", "gateway.registration.enabled=false", "--set", "platformBootstrap.enabled=false"]
        run(template, input_data=json.dumps(saved or {}))

    def platform_upgrade(self, settings):
        cmd = self.helm + ["upgrade", self.a.platform_release, self.platform_chart, "-n", "platform", "--reset-then-reuse-values"]
        for setting in settings:
            cmd += ["--set", setting]
        self.apply(cmd)

    def apply(self, cmd):
        wait = ["--wait", "--wait-for-jobs", "--timeout", self.a.timeout]
        run(cmd + wait + ["--dry-run=server", "--hide-secret"])
        run(cmd + wait)

    def dry_run(self, cmd):
        run(cmd + ["--wait", "--wait-for-jobs", "--timeout", self.a.timeout, "--dry-run=server", "--hide-secret"])

    def no_legacy_application_resources(self):
        manifest = run(self.helm + ["get", "manifest", self.a.platform_release, "-n", "platform"])
        try:
            resources = list(yaml.safe_load_all(manifest))
        except yaml.YAMLError as exc:
            raise DeploymentError("cannot inspect the installed platform manifest") from exc
        for resource in resources:
            if not isinstance(resource, dict):
                continue
            metadata = resource.get("metadata", {})
            namespace, kind, name = metadata.get("namespace", "platform"), resource.get("kind"), metadata.get("name", "")
            if namespace not in ("platform", "kube-system", "tailscale"):
                return False
            if kind == "Ingress" and name != "platform-authentik-portal":
                return False
            if kind == "Middleware" and name != "platform-external-https":
                return False
            if kind == "ConfigMap" and name == "platform-authentik-blueprint" and set(resource.get("data", {})) - {"platform-mfa.yaml"}:
                return False
        return True

    def prepare_clean_platform(self, auth, identity_values):
        if auth.get("applicationNamespace") or not self.no_legacy_application_resources():
            raise DeploymentError("legacy platform-owned application resources require a separate reviewed migration")
        tailscale = auth.get("tailscale", {})
        if not all(tailscale.get(key) for key in ("enabled", "httpsIngress", "isolationManaged", "isolationAcknowledged")):
            raise DeploymentError("prepare and verify shared Tailscale isolation before gateway setup")
        if not identity_values.get("policyConfigured"):
            raise DeploymentError("verify the shared Authentik MFA policy before gateway setup")
        if identity_values.get("baseUrl") != self.a.origin:
            raise DeploymentError("shared Authentik base URL must match the requested gateway origin")
        if auth.get("gatewayAdminGroups", ["system:masters"]) != ["system:masters"]:
            raise DeploymentError("application gateway requires the standard platform administrator group")
        if not auth.get("enabled") and not self.a.enable_shared_gateway:
            raise DeploymentError("pass --enable-shared-gateway only after verifying the shared gateway prerequisites")
        if not auth.get("enabled"):
            isolation = self.obj("networkpolicy", "platform-traefik-gateway-only", "kube-system")
            expected = {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "traefik"}}, "policyTypes": ["Ingress"],
                        "ingress": [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "tailscale"}},
                                               "podSelector": {"matchLabels": {"home-platform.hehmde.dev/gateway-proxy": "platform-gateway"}}}],
                                     "ports": [{"protocol": "TCP", "port": "web"}]}]}
            if not isolation or isolation.get("spec") != expected:
                raise DeploymentError("installed Tailscale ingress isolation does not match the required policy")
        settings = ["authorization.applicationOwnedGateway=true", "authorization.applicationOwnedGatewayMigrationAcknowledged=true",
                    "identity.authentik.applicationRegistrationGuardEnabled=true"]
        if not auth.get("enabled"):
            host = self.a.origin.removeprefix("https://")
            settings += ["authorization.enabled=true", "authorization.domain=" + host, "authorization.authHost=" + host]
        elif "https://" + str(auth.get("authHost", "")) != self.a.origin or auth.get("domain") != auth.get("authHost"):
            raise DeploymentError("application origin must equal the existing shared gateway origin")
        self.platform_upgrade(settings)

    def ensure_platform(self):
        identity = self.kube("auth", "whoami", "-o", "json")
        if "system:masters" not in identity.get("status", {}).get("userInfo", {}).get("groups", []):
            raise DeploymentError("the selected Kubernetes identity must belong to system:masters")
        installed = self.release("platform", self.a.platform_release)
        if not installed:
            raise DeploymentError("shared platform must be installed and bootstrapped first")
        try:
            metadata = yaml.safe_load((Path(self.platform_chart) / "Chart.yaml").read_text(encoding="utf-8"))
            chart = f"{metadata['name']}-{metadata['version']}"
        except (OSError, KeyError, TypeError, yaml.YAMLError) as exc:
            raise DeploymentError("cannot read committed platform chart metadata") from exc
        if installed.get("chart") != chart and not self.a.allow_platform_chart_change:
            raise DeploymentError("installed platform chart differs; review the shared upgrade and pass --allow-platform-chart-change")
        current = self.release_values("platform", self.a.platform_release)
        auth, identity_values = current.get("authorization", {}), current.get("identity", {}).get("authentik", {})
        if not identity_values.get("enabled"):
            raise DeploymentError("configure shared Authentik before deploying an application")
        self.require_secret("platform", identity_values.get("credentialsSecret", "platform-authentik"))
        self.require_secret("platform", current.get("postgres", {}).get("adminSecret", {}).get("name", "platform-postgres-admin"))
        if identity_values.get("applicationBlueprint") or identity_values.get("applicationBlueprintConfigMap"):
            raise DeploymentError("remove the legacy blueprint configuration through a reviewed platform migration")
        if not auth.get("applicationOwnedGateway"):
            self.prepare_clean_platform(auth, identity_values)
            current = self.release_values("platform", self.a.platform_release)
            auth, identity_values = current.get("authorization", {}), current.get("identity", {}).get("authentik", {})
        if not (auth.get("enabled") and auth.get("tailscale", {}).get("httpsIngress")):
            raise DeploymentError("configure the shared Authentik Tailscale gateway before deploying an application")
        if "https://" + str(auth.get("authHost", "")) != self.a.origin or auth.get("domain") != auth.get("authHost"):
            raise DeploymentError("application origin must equal the existing shared gateway origin")
        if not identity_values.get("applicationRegistrationGuardEnabled"):
            self.platform_upgrade(["identity.authentik.applicationRegistrationGuardEnabled=true"])
        policy = self.obj("validatingadmissionpolicy", POLICY)
        binding = self.obj("validatingadmissionpolicybinding", POLICY)
        if not guard_is_safe(policy, binding, self.a.platform_release):
            raise DeploymentError("installed registration guard or binding is absent, changed, or not platform-owned")
        current = self.release_values("platform", self.a.platform_release)
        if not current.get("identity", {}).get("authentik", {}).get("applicationRegistrationSlotEnabled"):
            if self.obj("configmap", SLOT, "platform"):
                raise DeploymentError("registration slot exists before protected mount")
            self.platform_upgrade(["identity.authentik.applicationRegistrationSlotEnabled=true"])
        run(self.kubectl + ["-n", "platform", "rollout", "status", "deployment/platform-authentik-worker", "--timeout", self.a.timeout])

    def app_command(self, active, acknowledged=""):
        a = self.a
        cmd = self.helm + ["upgrade", "--install", a.release, self.app_chart, "-n", a.namespace,
                           "--reset-then-reuse-values", "-f", str(Path(a.values).resolve())]
        for name, digest in sorted(self.images.items()):
            cmd += ["--set-string", f"components.{name}.image.digest={digest}"]
        for key, value in sorted(self.config.items()):
            cmd += ["--set-json", f"applicationConfig.data.{key}={json.dumps(value)}"]
        cmd += ["--set-string", "gateway.origin=" + a.origin, "--set", "gateway.registration.enabled=true",
                "--set", "gateway.routes.enabled=" + str(active).lower(),
                "--set", "gateway.policyConfigured=" + str(active).lower(),
                "--set-string", "gateway.acknowledgedBlueprintSha256=" + acknowledged]
        return cmd

    def slot_content(self):
        slot = self.obj("configmap", SLOT, "platform")
        if not slot:
            raise DeploymentError("application registration is absent")
        annotations = slot.get("metadata", {}).get("annotations", {})
        if (annotations.get("meta.helm.sh/release-name") != self.a.release
                or annotations.get("meta.helm.sh/release-namespace") != self.a.namespace):
            raise DeploymentError("application registration belongs to another release")
        body = slot.get("data", {}).get("application.yaml")
        if not isinstance(body, str) or not body:
            raise DeploymentError("application registration has no blueprint")
        return body

    def slot_hash(self):
        return hashlib.sha256(self.slot_content().encode("utf-8")).hexdigest()

    def preflight_identity(self):
        if self.obj("configmap", authentik_gateway.LOCK, "platform"):
            raise DeploymentError("outpost writer lock already exists; inspect the current writer before retrying")
        with authentik_gateway.port_forward(self.kubectl) as (port, process):
            api = authentik_gateway.API(port, process, self.api_token)
            authentik_gateway.preflight(api)

    def reconcile_identity(self, expected_hash):
        content = self.slot_content()
        if hashlib.sha256(content.encode("utf-8")).hexdigest() != expected_hash:
            raise DeploymentError("application registration changed before identity reconciliation")
        with authentik_gateway.port_forward(self.kubectl) as (port, process):
            api = authentik_gateway.API(port, process, self.api_token)
            authentik_gateway.preflight(api)
            provider = authentik_gateway.wait_for_import(api, self.slug, self.a.origin, content, self.a.import_timeout)
            with authentik_gateway.OutpostLock(self.kubectl, run) as lock:
                if self.slot_hash() != expected_hash:
                    raise DeploymentError("application registration changed during identity reconciliation")
                try:
                    current_provider = authentik_gateway.verify_import(api, self.slug, self.a.origin, content)
                except authentik_gateway.PendingImport as exc:
                    raise DeploymentError("blueprint import changed during identity reconciliation") from exc
                if current_provider != provider:
                    raise DeploymentError("application provider changed during identity reconciliation")
                try:
                    authentik_gateway.reconcile_outpost(api, lock, provider)
                except authentik_gateway.ReconciliationError as exc:
                    if lock.retain:
                        raise DeploymentError("outpost update was not confirmed; writer lock retained for administrator review") from exc
                    raise
                if self.slot_hash() != expected_hash:
                    raise DeploymentError("application registration changed during identity reconciliation")

    def deploy(self):
        if not self.obj("namespace", self.a.namespace):
            raise DeploymentError("create the application namespace and its pull Secret before running this command")
        initial = self.release(self.a.namespace, self.a.release)
        initial_gateway = self.release_values(self.a.namespace, self.a.release).get("gateway", {}) if initial else {}
        initial_active = initial_gateway.get("routes", {}).get("enabled", False)
        if not isinstance(initial_active, bool):
            raise DeploymentError("installed gateway route state is invalid")
        self.preflight_application(initial)
        self.preflight_identity()
        self.ensure_platform()
        current = self.release(self.a.namespace, self.a.release)
        gateway = self.release_values(self.a.namespace, self.a.release).get("gateway", {}) if current else {}
        active = gateway.get("routes", {}).get("enabled", False)
        if not isinstance(active, bool):
            raise DeploymentError("installed gateway route state is invalid")
        if active:
            ack = gateway.get("acknowledgedBlueprintSha256", "")
            if not gateway.get("policyConfigured") or not re.fullmatch(r"[0-9a-f]{64}", str(ack)) or self.slot_hash() != ack:
                raise DeploymentError("active gateway acknowledgment is missing or differs from its registration")
            print("Updating the active application; preserving its existing gateway acknowledgment.")
            self.dry_run(self.app_command(True, ack))
            self.reconcile_identity(ack)
            self.apply(self.app_command(True, ack))
            return
        print("Installing the application with routes disabled.")
        self.apply(self.app_command(False))
        before = self.slot_hash()
        print("Waiting for Authentik import and reconciling the embedded outpost.")
        self.reconcile_identity(before)
        if self.slot_hash() != before:
            raise DeploymentError("registration changed during identity reconciliation")
        self.apply(self.app_command(True, before))
        print("Application routes enabled; verify user membership, MFA, allowed and denied requests, and media traffic.")


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("kubeconfig", "context", "chart-repo", "chart-commit", "values", "release", "namespace", "origin"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--platform-release", default="home-platform")
    p.add_argument("--enable-shared-gateway", action="store_true", help="explicitly enable a previously prepared and verified shared gateway")
    p.add_argument("--allow-platform-chart-change", action="store_true", help="allow a separately reviewed shared platform chart change")
    p.add_argument("--authentik-token-file", required=True, help="private file containing a scoped Authentik API token")
    p.add_argument("--acknowledge-exclusive-writer", action="store_true", help="confirm every outpost writer follows the shared lock")
    p.add_argument("--confirm-complete-policy-visibility", action="store_true", help="confirm the token has global read access to all policy bindings")
    p.add_argument("--import-timeout", type=int, default=300, help="seconds to wait for blueprint import (15–1800)")
    p.add_argument("--image-digest", action="append", default=[], metavar="COMPONENT=sha256:...")
    p.add_argument("--config", action="append", default=[], metavar="KEY=VALUE", help="non-secret applicationConfig.data override")
    p.add_argument("--timeout", default="10m")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        values, images, config = parse_inputs(args)
        token = authentik_gateway.read_token(args.authentik_token_file)
        repo = Path(args.chart_repo).resolve(strict=True)
        with tempfile.TemporaryDirectory(prefix="application-gateway-") as tmp:
            archive = Path(tmp) / "charts.tar"
            run(["git", "-c", "safe.directory=" + str(repo), "-C", str(repo), "archive", args.chart_commit, "helm/home-platform", "helm/application", "-o", str(archive)])
            with tarfile.open(archive) as tar:
                tar.extractall(tmp, filter="data")
            Operator(args, values, images, config, Path(tmp) / "helm/home-platform", Path(tmp) / "helm/application", token).deploy()
    except (DeploymentError, authentik_gateway.ReconciliationError, OSError, tarfile.TarError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1
    except (KeyError, TypeError, ValueError, UnicodeError):
        print("Stopped: invalid or unexpected input or cluster state", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
