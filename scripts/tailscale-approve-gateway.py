"""Approve only the current managed gateway proxy for its Tailscale Service."""

import base64
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


class PendingHost(Exception):
    pass


def kubectl(*args):
    return json.loads(
        subprocess.check_output(["kubectl", *args], stderr=subprocess.DEVNULL)
    )


def service_name(origin):
    match = re.fullmatch(
        r"https://([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\.([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.ts\.net)",
        origin,
    )
    if not match:
        raise ValueError("Invalid gateway origin")
    return match.group(1)


def platform_owned(annotations):
    return (
        annotations.get("meta.helm.sh/release-name") == "home-platform"
        and annotations.get("meta.helm.sh/release-namespace") == "platform"
    )


def current_host(name):
    ingress = kubectl(
        "-n",
        "kube-system",
        "get",
        "ingress",
        "platform-tailscale-gateway",
        "-o",
        "json",
    )
    metadata, spec = ingress.get("metadata", {}), ingress.get("spec", {})
    annotations = metadata.get("annotations", {})
    if (
        not platform_owned(annotations)
        or annotations.get("tailscale.com/proxy-group") != "platform-gateway"
        or spec.get("ingressClassName") != "tailscale"
        or spec.get("tls") != [{"hosts": [name]}]
    ):
        raise ValueError("Managed gateway ingress does not match the expected service")
    group = kubectl("get", "proxygroup", "platform-gateway", "-o", "json")
    group_spec = group.get("spec", {})
    if (
        not platform_owned(group.get("metadata", {}).get("annotations", {}))
        or group_spec.get("type") != "ingress"
        or group_spec.get("proxyClass") != "platform-gateway-isolated"
    ):
        raise ValueError("Expected the platform-owned isolated ingress ProxyGroup")
    if not any(
        c.get("type") == "ProxyGroupReady" and c.get("status") == "True"
        for c in group.get("status", {}).get("conditions", [])
    ):
        raise PendingHost("Gateway ProxyGroup is not ready")
    devices = group.get("status", {}).get("devices", [])
    if len(devices) != 1:
        raise ValueError("Expected exactly one gateway proxy")
    statefulset = kubectl(
        "-n", "tailscale", "get", "statefulset", "platform-gateway", "-o", "json"
    )
    pod = kubectl("-n", "tailscale", "get", "pod", "platform-gateway-0", "-o", "json")
    uid = statefulset.get("metadata", {}).get("uid")
    if not uid or not any(
        o.get("kind") == "StatefulSet"
        and o.get("uid") == uid
        and o.get("controller") is True
        for o in pod.get("metadata", {}).get("ownerReferences", [])
    ):
        raise ValueError("Gateway pod ownership cannot be verified")
    if not any(
        c.get("type") == "Ready" and c.get("status") == "True"
        for c in pod.get("status", {}).get("conditions", [])
    ):
        raise PendingHost("Gateway proxy pod is not ready")
    status = kubectl(
        "-n",
        "tailscale",
        "exec",
        "platform-gateway-0",
        "-c",
        "tailscale",
        "--",
        "tailscale",
        "status",
        "--json",
    )
    node = status.get("Self", {})
    dns = node.get("DNSName", "").rstrip(".").split(".")[0]
    if not dns or devices[0].get("hostname") != dns or not node.get("ID"):
        raise ValueError("Gateway proxy identity does not match the ProxyGroup")
    return node["ID"]


def request_json(url, token=None, data=None):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if data is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(data).encode()
    with urllib.request.urlopen(
        urllib.request.Request(url, data=data, headers=headers), timeout=30
    ) as response:
        return json.load(response)


def operator_token():
    secret = kubectl(
        "-n", "tailscale", "get", "secret", "operator-oauth", "-o", "json"
    )["data"]
    credentials = {
        key: base64.b64decode(secret[key], validate=True).decode()
        for key in ("client_id", "client_secret")
    }
    credentials.update(
        grant_type="client_credentials",
        scope="services devices:core",
        tags="tag:k8s-operator",
    )
    request = urllib.request.Request(
        "https://api.tailscale.com/api/v2/oauth/token",
        urllib.parse.urlencode(credentials).encode(),
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["access_token"]


def configured_host(state):
    if isinstance(state, str):
        return state == "ready" or "config-valid" in (
            item.strip() for item in state.split(",")
        )
    return isinstance(state, list) and "config-valid" in state


def approve(name, node_id, token, attempts=24):
    base = "https://api.tailscale.com/api/v2/tailnet/-/services/" + urllib.parse.quote(
        "svc:" + name, safe=""
    )
    for attempt in range(attempts):
        try:
            hosts = request_json(base + "/devices", token).get("hosts", [])
        except urllib.error.HTTPError as error:
            if error.code != 404 or attempt + 1 == attempts:
                raise
            time.sleep(5)
            continue
        matches = [h for h in hosts if h.get("nodeId") == node_id]
        if len(matches) > 1:
            raise ValueError("Duplicate service host identity")
        if matches and configured_host(matches[0].get("configured")):
            break
        if attempt + 1 == attempts:
            raise PendingHost("Gateway service host was not registered in time")
        time.sleep(5)
    url = base + "/device/" + urllib.parse.quote(node_id, safe="") + "/approved"
    before = request_json(url, token)
    if (
        type(before.get("approved")) is not bool
        or type(before.get("autoApproved")) is not bool
    ):
        raise ValueError("Invalid service host approval response")
    if not (before["approved"] or before["autoApproved"]):
        if current_host(name) != node_id:
            raise ValueError("Gateway proxy changed before approval")
        result = request_json(url, token, {"approved": True})
        if result.get("approved") is not True:
            raise ValueError("Gateway service host approval failed")
    after = request_json(url, token)
    if after.get("approved") is not True and after.get("autoApproved") is not True:
        raise ValueError("Gateway service host approval could not be verified")
    if current_host(name) != node_id:
        raise ValueError("Gateway proxy changed during approval verification")


def main():
    if len(sys.argv) != 2:
        raise ValueError("Gateway origin is required")
    name = service_name(sys.argv[1])
    for attempt in range(24):
        try:
            node_id = current_host(name)
            break
        except (PendingHost, subprocess.CalledProcessError):
            if attempt == 23:
                raise PendingHost(
                    "Managed gateway resources did not become ready in time"
                )
            time.sleep(5)
    approve(name, node_id, operator_token())
    print("Verified approval for the managed Tailscale gateway service host.")


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as error:
        sys.exit(
            "Cannot approve the gateway service host (Tailscale API HTTP %s). Check operator OAuth services and devices:core permissions, then retry setup."
            % error.code
        )
    except (ValueError, PendingHost) as error:
        sys.exit(
            "Cannot approve the gateway service host: %s. Check gateway state and retry setup."
            % error
        )
    except Exception:
        sys.exit(
            "Cannot approve the gateway service host. Check Kubernetes access, operator OAuth permissions and Tailscale connectivity, then retry setup."
        )
