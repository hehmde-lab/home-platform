#!/usr/bin/env bash
# Run from a trusted checkout with a reviewed application values file.
set -Eeuo pipefail
set +x
umask 077

fail() {
  echo "$*" >&2
  exit 1
}

app=${APP_NAME:-}
values=${APP_VALUES_FILE:-}
overrides=${APP_OVERRIDES_FILE:-}
verified=${GATEWAY_ACCESS_VERIFIED:-false}
downtime=${ALLOW_ROUTE_DOWNTIME:-false}
kubeconfig=${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}
mode=deploy
mode_set=false
while (($#)); do
  case "$1" in
  deploy | register | activate)
    [[ $mode_set == false ]] || fail "Specify only one mode"
    mode=$1
    mode_set=true
    shift
    ;;
  --app | --values | --overrides | --kubeconfig)
    (($# >= 2)) || fail "Missing value for $1"
    case "$1" in
    --app) app=$2 ;;
    --values) values=$2 ;;
    --overrides) overrides=$2 ;;
    --kubeconfig) kubeconfig=$2 ;;
    esac
    shift 2
    ;;
  --verify-access)
    verified=true
    shift
    ;;
  --allow-route-downtime)
    downtime=true
    shift
    ;;
  *) fail "Usage: $0 [deploy|register|activate] [--app NAME] [--values FILE] [--overrides FILE] [--kubeconfig FILE] [--verify-access] [--allow-route-downtime]" ;;
  esac
done
if [[ -z $app ]]; then
  [[ -t 0 ]] || fail "Provide --app NAME or run interactively"
  read -r -p 'Application release and namespace: ' app
fi
[[ $app =~ ^[a-z0-9]+(-[a-z0-9]+)*$ && ${#app} -le 48 ]] || fail "Invalid application name"
case "$app" in
platform | tailscale | default | kube-*) fail "Reserved application namespace" ;;
esac
for setting in "$verified" "$downtime"; do
  [[ $setting == true || $setting == false ]] || fail "Expected true or false for gateway acknowledgments"
done

confirm_access() {
  [[ -t 0 ]] || fail "A terminal is required to verify membership, denial, MFA and recovery before activation."
  echo "Verify the app users group, nonmember denial, MFA, recovery and shared outpost assignment."
  read -r -p 'Type VERIFIED to continue: ' answer
  [[ $answer == VERIFIED ]] || fail "Verification not confirmed; setup stopped."
  verified=true
}

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
export KUBECONFIG=$kubeconfig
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
    sys.exit("Gateway origin changed. Register with routes closed before activation. Use --allow-route-downtime for active routes.")
print(str(enabled).lower())
' "$origin" "$mode" "$downtime")
fi

if [[ $mode == activate ]]; then
  if [[ $verified != true ]]; then confirm_access; fi
  [[ $existing == deployed ]] || fail "Complete registration before activation"
elif [[ $existing == failed && $downtime != true ]]; then
  fail "Inspect the failed release before rerunning with --allow-route-downtime"
else
  values=${values:-$root/../$app/platform-values.yaml}
  if [[ ! -f $values || ! -r $values ]]; then
    [[ -t 0 ]] || fail "Missing application values file: $values; use --values FILE"
    read -r -p "Application values file [$values]: " entered_values
    values=${entered_values:-$values}
  fi
  [[ -f $values && -r $values ]] || fail "Missing application values file: $values"
  inputs=(-f "$values")
  if [[ -n $overrides ]]; then
    [[ -f $overrides && -r $overrides ]] || fail "Missing application overrides"
    inputs+=(-f "$overrides")
  fi
  publish=false
  if [[ $active == true && $downtime != true ]]; then
    [[ $mode == deploy ]] || fail "Refusing to close active routes without --allow-route-downtime"
    if [[ $verified != true ]]; then confirm_access; fi
    # An unchanged registration can use the previous revision's evidence.
    publish=true
  fi
  # Resolve the chart's opt-in using Helm's own values merge, without rendering
  # application resources or placing credentials in values or command arguments.
  registry_chart=$(mktemp -d)
  trap 'rm -rf -- "$registry_chart"' EXIT
  mkdir -p "$registry_chart/templates"
  printf 'apiVersion: v2\nname: registry-preflight\nversion: 0.1.0\n' >"$registry_chart/Chart.yaml"
  printf 'registryPullSecret: {enabled: false, name: ghcr-pull}\n' >"$registry_chart/values.yaml"
  cat >"$registry_chart/templates/preflight.yaml" <<'TEMPLATE'
apiVersion: v1
kind: ConfigMap
metadata:
  name: registry-preflight
data:
  setting: {{ .Values.registryPullSecret | toJson | b64enc | quote }}
TEMPLATE
  setting=$(helm template registry-preflight "$registry_chart" "${inputs[@]}" | python3 -c '
import base64, json, re, sys
text = sys.stdin.read()
match = re.search(r"^  setting: \x22([A-Za-z0-9+/=]+)\x22$", text, re.M)
if not match: sys.exit("Cannot inspect registry configuration")
value = json.loads(base64.b64decode(match.group(1), validate=True))
if not isinstance(value, dict) or type(value.get("enabled")) is not bool: sys.exit("Invalid registry configuration")
name = value.get("name")
if value["enabled"] and (not isinstance(name, str) or len(name) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", part) and len(part) <= 63 for part in name.split("."))): sys.exit("Invalid registry Secret name")
print(name if value["enabled"] else "")
') || fail "Cannot determine application registry Secret"
  rm -rf -- "$registry_chart"
  trap - EXIT
  if [[ -n $setting ]]; then
    kubectl create namespace "$app" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
    state=$(kubectl -n "$app" get secret "$setting" --ignore-not-found -o 'go-template={{.type}} {{if index .data ".dockerconfigjson"}}present{{end}}') || fail "Cannot inspect application registry Secret"
    if [[ -n $state && $state != 'kubernetes.io/dockerconfigjson present' ]]; then
      fail "Existing application registry Secret has the wrong type or is missing credentials"
    fi
    if [[ -z $state ]]; then
      [[ -t 0 ]] || fail "A terminal is required to create the application registry Secret"
      read -r -p 'Application image registry username: ' registry_user
      unset registry_token
      read -r -s -p 'Application image registry read token (input hidden): ' registry_token
      echo
      [[ -n $registry_user && -n $registry_token && ${#registry_token} -le 2048 ]] || fail "Registry username and read token are required"
      if ! printf '%s\0%s' "$registry_user" "$registry_token" | python3 -c '
import base64, json, sys
user, token = sys.stdin.buffer.read().split(b"\0", 1)
auth = base64.b64encode(user + b":" + token).decode("ascii")
config = json.dumps({"auths": {"ghcr.io": {"auth": auth}}})
json.dump({"apiVersion":"v1", "kind":"Secret", "metadata":{"name":sys.argv[1], "namespace":sys.argv[2]}, "type":"kubernetes.io/dockerconfigjson", "stringData":{".dockerconfigjson":config}}, sys.stdout)
' "$setting" "$app" | kubectl create -f - >/dev/null 2>&1; then
        unset registry_user registry_token
        fail "Could not create application registry Secret"
      fi
      unset registry_user registry_token
    fi
  fi
  helm upgrade --install "$app" "$chart" "${args[@]}" --create-namespace --reset-values "${inputs[@]}" \
    --set gateway.registration.enabled=true --set gateway.automaticReconciliation=true \
    --set gateway.routes.enabled="$publish" --set gateway.policyConfigured="$publish"
  if [[ $publish == true || $mode == register ]]; then exit 0; fi
  if [[ $verified != true ]]; then
    echo "Routes remain closed until access is verified."
    confirm_access
  fi
fi

# Reuse the registered inputs, including image digests, even if local files changed.
helm upgrade "$app" "$chart" "${args[@]}" --reset-then-reuse-values \
  --set gateway.registration.enabled=true --set gateway.automaticReconciliation=true \
  --set gateway.routes.enabled=true --set gateway.policyConfigured=true
