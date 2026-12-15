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
downtime=${ALLOW_ROUTE_DOWNTIME:-false}
kubeconfig=${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}
mode=deploy
mode_set=false
release_repo=
release_tmp=
while (($#)); do
  case "$1" in
  deploy | register | activate)
    [[ $mode_set == false ]] || fail "Specify only one mode"
    mode=$1
    mode_set=true
    shift
    ;;
  --app | --values | --overrides | --kubeconfig | --latest-release)
    (($# >= 2)) || fail "Missing value for $1"
    case "$1" in
    --app) app=$2 ;;
    --values) values=$2 ;;
    --overrides) overrides=$2 ;;
    --kubeconfig) kubeconfig=$2 ;;
    --latest-release) release_repo=$2 ;;
    esac
    shift 2
    ;;
  --verify-access)
    shift
    ;;
  --allow-route-downtime)
    downtime=true
    shift
    ;;
  *) fail "Usage: $0 [deploy|register|activate] [--app NAME] [--values FILE] [--overrides FILE] [--kubeconfig FILE] [--latest-release OWNER/REPOSITORY] [--verify-access] [--allow-route-downtime]" ;;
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
[[ $downtime == true || $downtime == false ]] || fail "Expected true or false for ALLOW_ROUTE_DOWNTIME"

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
if [[ -n $release_repo ]]; then
  [[ $mode != activate && -z $values && -z $overrides ]] || fail "--latest-release cannot be combined with activate, --values or --overrides"
  repo=$release_repo
  [[ $app =~ ^[a-z0-9]+(-[a-z0-9]+)*$ && $repo =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || {
    echo 'Invalid app or repository' >&2
    exit 1
  }
  release_tmp=$(mktemp -d)
  tmp=$release_tmp
  trap 'rm -rf -- "$release_tmp"' EXIT
  gh run list --repo "$repo" --workflow publish-images.yml --branch main --status success --limit 1 --json databaseId,headSha,attempt,url >"$tmp/run.json"
  read -r run sha attempt url < <(python3 -c '
import json,re,sys
r=json.load(open(sys.argv[1]))
if len(r)!=1: sys.exit("No successful publication found")
x=r[0]; sha=x["headSha"]
if not re.fullmatch(r"[a-f0-9]{40}",sha): sys.exit("Invalid source SHA")
print(x["databaseId"],sha,x["attempt"],x["url"])
' "$tmp/run.json")
  [[ -n ${run:-} && -n ${sha:-} && -n ${attempt:-} ]] || {
    echo 'Invalid run metadata' >&2
    exit 1
  }
  gh run download "$run" --repo "$repo" --name release-manifest --dir "$tmp"
  python3 - "$tmp/release.json" "$tmp/overrides.json" "$repo" "$sha" "$run" "$attempt" <<'PY'
import json, re, sys
source, output, repo, sha, run, attempt = sys.argv[1:]
with open(source) as f: release = json.load(f)
if (release.get('schemaVersion') != 1 or release.get('source') != {'repository': repo, 'sha': sha}
        or release.get('release') != f'run-{run}-{attempt}'):
    sys.exit('Release identity does not match the selected workflow run')
components = release.get('components')
if not isinstance(components, dict) or not components:
    sys.exit('Invalid components')
overrides = {}
for name, item in components.items():
    expected = f'ghcr.io/{repo.lower()}/{name}'
    if (not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name)
            or item.get('repository') != expected
            or not re.fullmatch(r'sha256:[a-f0-9]{64}', item.get('digest', ''))):
        sys.exit('Invalid component record')
    overrides[name] = {'image': {'repository': expected, 'digest': item['digest']}}
with open(output, 'w') as f: json.dump({'components': overrides}, f)
print(json.dumps(release, indent=2))
PY
  gh api "repos/$repo/contents/platform-values.yaml?ref=$sha" -H 'Accept: application/vnd.github.raw+json' >"$tmp/values.yaml"
  [[ -s $tmp/values.yaml ]] || {
    echo 'Missing application values' >&2
    exit 1
  }
  # Use Helm's own parser and merge rules to inspect the declared component set.
  mkdir -p "$tmp/check/templates"
  printf 'apiVersion: v2\nname: release-check\nversion: 0.1.0\n' >"$tmp/check/Chart.yaml"
  printf 'components: {}\n' >"$tmp/check/values.yaml"
  printf 'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: release-check\ndata:\n  components: {{ .Values.components | toJson | b64enc | quote }}\n' >"$tmp/check/templates/check.yaml"
  helm template release-check "$tmp/check" -f "$tmp/values.yaml" >"$tmp/rendered.yaml"
  python3 - "$tmp/rendered.yaml" "$tmp/release.json" <<'PY'
import base64, json, re, sys
text = open(sys.argv[1]).read()
match = re.search(r'^  components: "([A-Za-z0-9+/=]+)"$', text, re.M)
if not match:
    sys.exit('Cannot inspect declared components')
declared = json.loads(base64.b64decode(match.group(1), validate=True))
with open(sys.argv[2]) as f: release = json.load(f)
if not isinstance(declared, dict) or set(declared) != set(release['components']):
    sys.exit('Release components do not match application values')
PY
  echo "Selected successful release: $url"
  values=$tmp/values.yaml
  overrides=$tmp/overrides.json
fi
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
    # An unchanged registration can use the previous revision's evidence.
    publish=true
  fi
  # Resolve the chart's opt-in using Helm's own values merge, without rendering
  # application resources or placing credentials in values or command arguments.
  registry_chart=$(mktemp -d)
  trap 'rm -rf -- "$registry_chart"; [[ -z $release_tmp ]] || rm -rf -- "$release_tmp"' EXIT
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
  if [[ -n $release_tmp ]]; then trap 'rm -rf -- "$release_tmp"' EXIT; else trap - EXIT; fi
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
fi

# Reuse the registered inputs, including image digests, even if local files changed.
helm upgrade "$app" "$chart" "${args[@]}" --reset-then-reuse-values \
  --set gateway.registration.enabled=true --set gateway.automaticReconciliation=true \
  --set gateway.routes.enabled=true --set gateway.policyConfigured=true
