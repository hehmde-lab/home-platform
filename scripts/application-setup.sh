#!/usr/bin/env bash
# Run from a trusted checkout with a reviewed application values file.
set -Eeuo pipefail
set +x
umask 077

fail() {
  echo "$*" >&2
  exit 1
}

app=${APP_NAME:?Set APP_NAME to the application release and namespace}
[[ $app =~ ^[a-z0-9]+(-[a-z0-9]+)*$ && ${#app} -le 48 ]] || fail "Invalid APP_NAME"
case "$app" in
platform | tailscale | default | kube-*) fail "Reserved application namespace" ;;
esac
mode=${1-deploy}
[[ $# -le 1 && $mode =~ ^(deploy|register|activate)$ ]] || fail "Usage: APP_NAME=name $0 [deploy|register|activate]"
verified=${GATEWAY_ACCESS_VERIFIED:-false}
downtime=${ALLOW_ROUTE_DOWNTIME:-false}
for setting in "$verified" "$downtime"; do
  [[ $setting == true || $setting == false ]] || fail "Expected true or false for gateway acknowledgments"
done

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
export KUBECONFIG=${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}
chart=$root/helm/application
# Pin both stages to the same portal, regardless of values-file overrides.
origin=$(kubectl -n platform get ingress platform-authentik-portal -o json | python3 -c '
import json, re, sys
spec = json.load(sys.stdin).get("spec", {})
rules = spec.get("rules", [])
if spec.get("ingressClassName") != "traefik" or len(rules) != 1:
    sys.exit("Expected a single Traefik portal rule")
host = rules[0].get("host", "")
label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
if not re.fullmatch(rf"{label}\.{label}\.ts\.net", host):
    sys.exit("Expected the Tailscale HTTPS portal hostname")
print("https://" + host)
') || fail "Cannot determine the shared gateway origin"
args=(--namespace "$app" --wait --wait-for-jobs --timeout 25m --set-string "gateway.origin=$origin")
# Inspect existing state before deciding whether to close published routes.
existing=$(helm list --namespace "$app" --filter "^$app$" -o json | python3 -c '
import json, sys
records = json.load(sys.stdin)
if not isinstance(records, list) or len(records) > 1:
    sys.exit("Unexpected Helm release listing")
if records:
    record = records[0]
    if record["name"] != sys.argv[1] or not record["chart"].startswith("application-"):
        sys.exit("Unexpected Helm release")
    print(record["status"])
' "$app")
active=false
if [[ -n $existing ]]; then
  [[ $existing == deployed || $existing == failed ]] || fail "Resolve existing Helm state: $existing"
  active=$(helm get values "$app" --namespace "$app" --all -o json | python3 -c '
import json, sys
gateway = json.load(sys.stdin)["gateway"]
enabled = gateway["routes"]["enabled"]
if type(enabled) is not bool:
    sys.exit("Cannot determine current gateway state")
origin, mode, downtime = sys.argv[1:]
if gateway.get("origin") != origin and (mode == "activate" or (enabled and downtime != "true")):
    sys.exit("Gateway origin changed. Register with routes closed before activation. Use ALLOW_ROUTE_DOWNTIME=true for active routes.")
print(str(enabled).lower())
' "$origin" "$mode" "$downtime")
fi

if [[ $mode == activate ]]; then
  [[ $verified == true ]] || fail "Verify membership and MFA, then set GATEWAY_ACCESS_VERIFIED=true"
  [[ $existing == deployed ]] || fail "Complete registration before activation"
elif [[ $existing == failed && $downtime != true ]]; then
  fail "Inspect the failed release before rerunning with ALLOW_ROUTE_DOWNTIME=true"
else
  values=${APP_VALUES_FILE:-$root/../$app/platform-values.yaml}
  [[ -f $values && -r $values ]] || fail "Missing application values file: $values"
  inputs=(-f "$values")
  if [[ -n ${APP_OVERRIDES_FILE:-} ]]; then
    [[ -f $APP_OVERRIDES_FILE && -r $APP_OVERRIDES_FILE ]] || fail "Missing application overrides"
    inputs+=(-f "$APP_OVERRIDES_FILE")
  fi
  publish=false
  if [[ $active == true && $downtime != true ]]; then
    [[ $mode == deploy && $verified == true ]] || fail "Refusing to close active routes without ALLOW_ROUTE_DOWNTIME=true"
    # An unchanged registration can use the previous revision's evidence.
    publish=true
  fi
  helm upgrade --install "$app" "$chart" "${args[@]}" --create-namespace --reset-values "${inputs[@]}" \
    --set gateway.registration.enabled=true --set gateway.automaticReconciliation=true \
    --set gateway.routes.enabled="$publish" --set gateway.policyConfigured="$publish"
  if [[ $publish == true || $mode == register ]]; then exit 0; fi
  if [[ $verified != true ]]; then
    echo "Routes remain closed. Verify the app users group, MFA and shared outpost assignment, then run:"
    echo "APP_NAME=$app GATEWAY_ACCESS_VERIFIED=true $0 activate"
    exit 0
  fi
fi

# Reuse the registered inputs, including image digests, even if local files changed.
helm upgrade "$app" "$chart" "${args[@]}" --reset-then-reuse-values \
  --set gateway.registration.enabled=true --set gateway.automaticReconciliation=true \
  --set gateway.routes.enabled=true --set gateway.policyConfigured=true
