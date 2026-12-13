#!/usr/bin/env bash
# GitHub Packages and Tailscale tokens are prompted securely when needed.
# Run as root from a trusted copy on the initialized Debian server.
set -Eeuo pipefail
set +x
umask 077

[[ $EUID -eq 0 ]] || { echo 'Run as root (sudo bash scripts/setup-home-platform.sh).' >&2; exit 1; }
if [[ $# == 1 && $1 == --show-authentik-bootstrap-password ]]; then
  [[ -t 0 && -t 1 ]] || { echo 'A terminal is required to display the bootstrap password.' >&2; exit 1; }
  export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
  command -v kubectl >/dev/null && command -v python3 >/dev/null || { echo 'kubectl and python3 are required.' >&2; exit 1; }
  echo 'Initial authentik akadmin password (keep your terminal private):'
  kubectl -n platform get secret platform-authentik -o jsonpath='{.data.bootstrap-admin-password}' |
    python3 -c 'import base64,sys; data=base64.b64decode(sys.stdin.buffer.read(), validate=True); sys.exit("Bootstrap password is missing") if not data else sys.stdout.buffer.write(data+b"\n")'
  exit 0
fi
mode=setup
if [[ $# == 1 && $1 == --enable-authentik ]]; then mode=enable-authentik
elif [[ $# != 0 ]]; then echo 'Usage: sudo bash scripts/setup-home-platform.sh [--enable-authentik|--show-authentik-bootstrap-password]' >&2; exit 1
fi
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
. "$SCRIPT_DIR/k3s-encryption-check.sh"
[[ -r "$SCRIPT_DIR/tailscale-bootstrap.py" ]] || { echo 'Tailscale bootstrap script missing.' >&2; exit 1; }
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
export HELM_REGISTRY_CONFIG=/root/.config/helm/registry/config.json
PLATFORM_CHART='oci://ghcr.io/hehmde-lab/home-platform/charts/home-platform'
[[ -r $KUBECONFIG ]] || { echo 'K3s kubeconfig missing; initialize the server first.' >&2; exit 1; }
for executable in helm kubectl k3s openssl python3; do
  command -v "$executable" >/dev/null || { echo "Missing $executable; initialize the server first." >&2; exit 1; }
done
require_k3s_secretbox
kubectl get nodes >/dev/null

for path in /root/.config /root/.config/helm /root/.config/helm/registry "$HELM_REGISTRY_CONFIG"; do
  [[ ! -L $path ]] || { echo "Refusing symlinked Helm config path: $path" >&2; exit 1; }
done
if ! chart_metadata=$(helm show chart "$PLATFORM_CHART" 2>/dev/null); then
  [[ -t 0 ]] || { echo 'A terminal is required for GitHub Packages login.' >&2; exit 1; }
  echo 'Helm stores the GitHub classic read:packages token base64-encoded, not encrypted, in root-only config.'
  read -r -p 'GitHub username: ' username
  unset token
  read -r -s -p 'GitHub classic read:packages token (input hidden): ' token
  echo
  [[ -n $username && -n $token && ${#token} -le 2048 ]] || { echo 'A GitHub username and token are required.' >&2; exit 1; }
  mkdir -p /root/.config/helm/registry
  chmod 700 /root/.config/helm/registry
  if ! printf '%s' "$token" | helm registry login ghcr.io --username "$username" --password-stdin; then
    unset token
    echo 'GitHub Packages login failed.' >&2; exit 1
  fi
  unset token
  [[ -f $HELM_REGISTRY_CONFIG && ! -L $HELM_REGISTRY_CONFIG ]] || { echo 'Helm registry config missing.' >&2; exit 1; }
  chmod 600 "$HELM_REGISTRY_CONFIG"
  chart_metadata=$(helm show chart "$PLATFORM_CHART") || {
    echo 'Cannot access the private platform chart; check package permission and publication.' >&2; exit 1;
  }
fi
if [[ -f $HELM_REGISTRY_CONFIG ]]; then chmod 600 "$HELM_REGISTRY_CONFIG"; fi
chart_version=$(awk '/^version:/ {gsub(/"/, "", $2); print $2; exit}' <<<"$chart_metadata")
chart_source=$(awk '/^appVersion:/ {gsub(/"/, "", $2); print $2; exit}' <<<"$chart_metadata")
[[ $chart_version =~ ^0\.[1-9][0-9]*\.[1-9][0-9]*$ ]] || {
  echo 'Published platform chart has an invalid workflow version.' >&2; exit 1;
}
[[ $chart_source =~ ^[0-9a-f]{40}$ ]] || { echo 'Published platform chart has an invalid source commit.' >&2; exit 1; }
echo "Using platform chart version $chart_version from commit $chart_source."

verify_platform() {
  kubectl -n platform rollout status deployment/mysql --timeout=5m
  kubectl -n platform rollout status deployment/silo --timeout=5m
  for ((attempt=0; attempt<120; attempt++)); do
    [[ -n $(kubectl -n tailscale get deployment operator --ignore-not-found -o name) ]] && break
    sleep 5
  done
  kubectl -n tailscale rollout status deployment/operator --timeout=10m
}

marker=$(kubectl -n platform get configmap home-platform-fresh-install --ignore-not-found -o name 2>/dev/null || true)
create_marker=false
upgrade_existing=false
if [[ -z $marker ]]; then
  [[ $mode == setup ]] || { echo 'A managed existing platform release is required.' >&2; exit 1; }
  # Never adopt an existing release or retained volume implicitly.
  if helm status home-platform --namespace platform >/dev/null 2>&1; then
    echo 'An existing Home Platform release was found; use the documented upgrade procedure.' >&2
    exit 1
  fi
  for pv in platform-mysql-data platform-silo-data; do
    if [[ -n $(kubectl get pv "$pv" --ignore-not-found -o name) ]]; then
      echo "Existing volume $pv requires the documented recovery procedure." >&2
      exit 1
    fi
  done
  create_marker=true
elif helm status home-platform --namespace platform -o json 2>/dev/null | python3 -c 'import json,sys; sys.exit(json.load(sys.stdin)["info"]["status"] != "deployed")' 2>/dev/null; then
  if [[ $mode == setup ]]; then
    verify_platform
    echo 'Home Platform is installed; use the documented upgrade procedure for changes.'
    exit 0
  fi
  upgrade_existing=true
elif [[ $mode == enable-authentik ]]; then
  echo 'A deployed platform release is required.' >&2; exit 1
fi

# Bootstrap identity without exposing the experimental gateway or configuring an app.
identity_args=()
identity_enabled=false
if [[ $mode == enable-authentik ]]; then
  [[ -t 0 && -t 1 ]] || { echo 'A terminal is required to enable authentik.' >&2; exit 1; }
  if ! helm get values home-platform --namespace platform --all -o json | python3 -c 'import json,sys; values=json.load(sys.stdin); sys.exit(0 if values.get("authorization", {}).get("enabled") is False else 1)'; then
    echo 'Disable the authorization gateway before enabling experimental authentik.' >&2; exit 1
  fi
  echo 'This explicitly upgrades the existing release to the selected chart version and preserves its values.'
  initialize_identity=y
elif [[ -t 0 ]]; then
  read -r -p 'Initialize experimental authentik now? This does not expose a gateway. [y/N] ' initialize_identity || true
fi
if [[ -n ${initialize_identity:-} ]]; then
  case ${initialize_identity:-n} in
    y|Y|yes|YES)
      read -r -p 'Future HTTPS gateway origin (for example https://platform.example.ts.net): ' identity_origin
      [[ $identity_origin =~ ^https://[A-Za-z0-9][A-Za-z0-9.-]*(:[0-9]{1,5})?$ ]] || { echo 'Enter an HTTPS origin without a path.' >&2; exit 1; }
      identity_data=/var/lib/platform/authentik-postgres
      [[ -d /var/lib/platform && ! -L /var/lib/platform && ! -L $identity_data ]] || { echo 'Platform storage is missing or unsafe.' >&2; exit 1; }
      if [[ ! -d $identity_data ]]; then install -d -m 0700 -o 999 -g 999 "$identity_data"; fi
      identity_args=(--set identity.authentik.enabled=true --set identity.authentik.bootstrap.automated=true --set-string "identity.authentik.baseUrl=$identity_origin")
      identity_enabled=true ;;
    n|N|no|NO) ;;
    *) echo 'Enter yes or no.' >&2; exit 1 ;;
  esac
fi
wait_for_identity() {
  local revision
  revision=$(helm status home-platform --namespace platform -o json | python3 -c 'import json,sys; print(int(json.load(sys.stdin)["version"]))')
  [[ $revision =~ ^[1-9][0-9]*$ ]] || { echo 'Cannot determine Helm release revision.' >&2; exit 1; }
  kubectl -n platform wait --for=condition=complete "job/platform-authentik-bootstrap-$revision" --timeout=20m
  echo 'Authentik initialized without exposing a gateway. Use --show-authentik-bootstrap-password from a private terminal.'
}
if $upgrade_existing; then
  helm upgrade home-platform "$PLATFORM_CHART" --version "$chart_version" --namespace platform --reuse-values "${identity_args[@]}" --wait --timeout 10m
  verify_platform
  wait_for_identity
  exit 0
fi
if $create_marker; then
  kubectl create namespace platform --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  kubectl -n platform create configmap home-platform-fresh-install >/dev/null
fi
kubectl create namespace tailscale --dry-run=client -o yaml | kubectl apply -f - >/dev/null

# Persist generated values root-only so a lost cluster Secret can be restored.
credentials=/root/home-platform-credentials
install -d -m 0700 "$credentials"
ensure_secret() {
  local secret=$1 data_dir=$2
  shift 2
  if [[ -n $(kubectl -n platform get secret "$secret" --ignore-not-found -o name) ]]; then
    return
  fi
  local args=() key file
  for key in "$@"; do
    file="$credentials/$key"
    if [[ ! -f $file ]]; then
      if [[ -n $(find "$data_dir" -mindepth 1 -maxdepth 1 -print -quit) ]]; then
        echo "Existing $data_dir has data, but $file and $secret are missing; restore credentials first." >&2
        exit 1
      fi
      openssl rand -hex 16 > "$file"
      chmod 0600 "$file"
    fi
    args+=("--from-file=$key=$file")
  done
  kubectl -n platform create secret generic "$secret" "${args[@]}" >/dev/null
}
ensure_secret platform-mysql-admin /var/lib/platform/mysql MYSQL_ROOT_PASSWORD
ensure_secret platform-silo-admin /var/lib/platform/silo MINIO_ROOT_USER MINIO_ROOT_PASSWORD

python3 "$SCRIPT_DIR/tailscale-bootstrap.py"

helm upgrade --install home-platform "$PLATFORM_CHART" --version "$chart_version" --namespace platform \
  --set tailscaleOperator.enabled=true "${identity_args[@]}" --wait --timeout 10m
verify_platform
if $identity_enabled; then
  wait_for_identity
fi
echo 'Platform and Tailscale operator deployments rolled out; verify the operator node in the Tailscale console.'
echo "Back up $credentials securely outside this server; it contains administrator credentials."
