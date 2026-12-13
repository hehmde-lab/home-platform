#!/usr/bin/env python3
"""Derive narrowly scoped platform gateway values from an application declaration."""
import argparse
import re
import sys
from urllib.parse import urlsplit

import yaml


class UniqueKeysLoader(yaml.SafeLoader):
    pass


def unique_mapping(loader, node, deep=False):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in result:
            raise ValueError(f"duplicate YAML key: {key}")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueKeysLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)


def mapping(value, name):
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a mapping")
    return value


def dns(value, name):
    if not isinstance(value, str) or len(value) > 48 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value):
        raise ValueError(f"{name} must be a lowercase DNS label of at most 48 characters")
    return value


def port(value, name):
    if type(value) is not int or not 1 <= value <= 65535:
        raise ValueError(f"{name} must be a valid integer port")
    return value


def path(value, name):
    if not isinstance(value, str) or not re.fullmatch(r"/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*", value):
        raise ValueError(f"{name} must be a non-root absolute path")
    return value


def transform(source, origin, release, platform_namespace="platform", auth_origin=None, namespace=None):
    release = dns(release, "application release")
    platform_namespace = dns(platform_namespace, "platform namespace")
    source = mapping(source, "application values")
    def check_origin(value):
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.netloc != parsed.hostname
            or parsed.path or parsed.query or parsed.fragment
            or not re.fullmatch(r"[a-z0-9]+(?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9]+(?:[a-z0-9-]*[a-z0-9])?)*", parsed.hostname)):
            raise ValueError("origin must be an HTTPS DNS origin without port, path, credentials or query")
    check_origin(origin)
    auth_origin = auth_origin or origin
    check_origin(auth_origin)
    name = dns(source.get("nameOverride"), "nameOverride")
    infra = mapping(source.get("infrastructure"), "infrastructure")
    if infra.get("useNameConventions") is True:
        namespace = dns(namespace or infra.get("namespace") or release, "application namespace")
        if infra.get("namespace") and infra["namespace"] != namespace:
            raise ValueError("infrastructure.namespace must match application namespace")
        secret = dns(infra.get("credentialsSecretName") or f"{name}-platform-secret", "infrastructure.credentialsSecretName")
        provisioner = dns(infra.get("provisionerServiceAccountName") or f"{name}-provisioner", "infrastructure.provisionerServiceAccountName")
    else:
        declared_namespace = dns(infra.get("namespace"), "infrastructure.namespace")
        if namespace and namespace != declared_namespace:
            raise ValueError("infrastructure.namespace must match application namespace")
        namespace = declared_namespace
        secret = dns(infra.get("credentialsSecretName"), "infrastructure.credentialsSecretName")
        provisioner = dns(infra.get("provisionerServiceAccountName"), "infrastructure.provisionerServiceAccountName")
    gateway = mapping(source.get("gateway"), "gateway")
    if set(gateway) != {"routes", "media"}:
        raise ValueError("gateway must contain only routes and media")
    routes = mapping(gateway["routes"], "gateway.routes")
    if set(routes) != {"ui", "api"}:
        raise ValueError("gateway.routes must contain exactly ui and api")
    components = mapping(source.get("components"), "components")
    targets = {}
    for role in ("ui", "api"):
        route = mapping(routes[role], f"gateway.routes.{role}")
        if "component" not in route or set(route) - {"component", "path"}:
            raise ValueError(f"gateway.routes.{role} requires component and optional path")
        component = dns(route["component"], f"{role} component")
        spec = mapping(components.get(component), f"component {component}")
        defaults = mapping(source.get("componentDefaults", {}), "componentDefaults")
        default_service = mapping(defaults.get("service", {}), "componentDefaults.service")
        component_service = mapping(spec.get("service", {}), f"component {component} service")
        service = {**default_service, **component_service}
        default_path = f"/{name}" if role == "ui" else f"/{name}/api"
        targets[role] = (component, path(route.get("path", default_path), f"{role} path"),
                         port(service.get("port"), f"{role} service port"),
                         port(service.get("targetPort"), f"{role} target port"))
    ui, api = targets["ui"], targets["api"]
    if any(len(f"{release}-{target[0]}") > 63 for target in (ui, api)):
        raise ValueError("generated service names must be at most 63 characters")
    if ui[0] == api[0] or not api[1].startswith(ui[1] + "/") or ui[3] != api[3]:
        raise ValueError("routes require distinct components, nested API path and matching workload ports")
    media = mapping(gateway["media"], "gateway.media")
    if not {"prefixKey", "endpointKey"} <= set(media) or set(media) - {"configMap", "prefixKey", "endpointKey"}:
        raise ValueError("gateway.media requires prefixKey and endpointKey and optional configMap")
    conventional = mapping(source.get("applicationConfig", {}), "applicationConfig")
    conventional_name = conventional.get("name") or f"{name}-platform-contract"
    uses_conventional = conventional.get("enabled") is True and media.get("configMap", conventional_name) == conventional_name
    if uses_conventional:
        config = mapping(conventional.get("data"), "applicationConfig.data")
    elif "configMap" in media:
        config = mapping(mapping(source.get("configMaps"), "configMaps").get(media["configMap"]), "media configMap")
    else:
        raise ValueError("gateway.media without configMap requires applicationConfig.enabled")
    media_path = path(config.get(media["prefixKey"]), "media prefix")
    if media_path == ui[1] or media_path.startswith(ui[1] + "/"):
        raise ValueError("media prefix must be distinct from the protected route")
    endpoint = urlsplit(config.get(media["endpointKey"], ""))
    expected_suffix = f".{platform_namespace}.svc.cluster.local"
    if endpoint.scheme != "http" or not endpoint.hostname or not endpoint.hostname.endswith(expected_suffix) or endpoint.path or endpoint.query or endpoint.fragment or endpoint.username or endpoint.password:
        raise ValueError("media endpoint must be an internal platform service HTTP origin")
    service_name = dns(endpoint.hostname[:-len(expected_suffix)], "media service")
    media_port = port(endpoint.port or 80, "media service port")
    blueprint = f"""version: 1
metadata:
  name: "{name.title()} access"
entries:
  - model: authentik_core.group
    identifiers: {{ name: "{name}-users" }}
    id: "{name}-users"
  - model: authentik_core.group
    identifiers: {{ name: "{name}-admins" }}
  - model: authentik_providers_proxy.proxyprovider
    id: "{name}-provider"
    identifiers: {{ name: "{name}-forward-auth" }}
    attrs:
      mode: forward_single
      external_host: "{origin}"
      authorization_flow: !Find [authentik_flows.flow, [slug, default-provider-authorization-implicit-consent]]
      invalidation_flow: !Find [authentik_flows.flow, [slug, default-provider-invalidation-flow]]
  - model: authentik_core.application
    id: "{name}-app"
    identifiers: {{ slug: "{name}" }}
    attrs:
      name: "{name.title()}"
      provider: !KeyOf "{name}-provider"
  - model: authentik_policies.policybinding
    identifiers:
      target: !KeyOf "{name}-app"
      order: 0
    attrs:
      group: !KeyOf "{name}-users"
"""
    return {"identity": {"authentik": {"baseUrl": auth_origin, "applicationBlueprintOrigin": origin, "applicationBlueprint": blueprint}},
            "authorization": {"applicationNamespace": namespace,
                              "frontendService": f"{release}-{ui[0]}", "frontendPort": ui[2],
                              "backendService": f"{release}-{api[0]}", "backendPort": api[2],
                              "protectedPrefix": ui[1], "apiPrefix": api[1],
                              "workloadPodSelector": {"app.kubernetes.io/name": name}, "workloadPort": ui[3],
                              "applicationCredentialsSecret": secret,
                              "credentialProvisionerUsers": [f"system:serviceaccount:{platform_namespace}:{provisioner}"],
                              "signedMedia": {"enabled": True, "path": media_path,
                                              "serviceName": service_name, "servicePort": media_port}}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("values")
    parser.add_argument("--origin", required=True, help="exact HTTPS Authentik gateway origin")
    parser.add_argument("--auth-origin", help="HTTPS Authentik origin when distinct from the application origin")
    parser.add_argument("--release", required=True, help="application Helm release name")
    parser.add_argument("--platform-namespace", default="platform")
    parser.add_argument("--namespace", help="application release namespace; defaults to its release name")
    args = parser.parse_args()
    try:
        with open(args.values, encoding="utf-8") as stream:
            result = transform(yaml.load(stream, Loader=UniqueKeysLoader), args.origin, args.release, args.platform_namespace, args.auth_origin, args.namespace)
        yaml.safe_dump(result, sys.stdout, sort_keys=False)
    except (ValueError, TypeError, KeyError, OSError, yaml.YAMLError) as exc:
        parser.exit(2, f"invalid application gateway configuration: {exc}\n")


if __name__ == "__main__":
    main()
