#!/usr/bin/env bash
# GitHub Packages and Tailscale tokens are prompted securely when needed.
# Run as root from a trusted copy on the initialized Debian server.
set -Eeuo pipefail
set +x
umask 077

[[ $EUID -eq 0 ]] || { echo 'Run as root (sudo bash scripts/setup-home-platform.sh).' >&2; exit 1; }
[[ $# == 0 || ( $# == 1 && $1 == --configure-platform-administrator ) ]] || {
  echo 'Usage: sudo bash scripts/setup-home-platform.sh [--configure-platform-administrator]' >&2; exit 1;
}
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

if [[ ${1:-} == --configure-platform-administrator ]]; then
  kubectl -n platform get deployment platform-authentik-server >/dev/null || {
    echo 'Initialize authentik and verify the administrator UID first.' >&2; exit 1;
  }
  kubectl -n platform rollout status deployment/platform-authentik-server --timeout=30s >/dev/null || {
    echo 'Authentik is not ready; complete its initialization first.' >&2; exit 1;
  }
  policy_failure=$(kubectl get validatingadmissionpolicy platform-protect-bootstrap -o jsonpath='{.spec.failurePolicy}') || {
    echo 'Platform bootstrap admission policy is missing; update the platform chart first.' >&2; exit 1;
  }
  binding_rule=$(kubectl get validatingadmissionpolicybinding platform-protect-bootstrap -o jsonpath='{.spec.policyName}{" "}{.spec.validationActions[*]}') || {
    echo 'Platform bootstrap admission binding is missing; update the platform chart first.' >&2; exit 1;
  }
  [[ $policy_failure == Fail && " $binding_rule " == *' platform-protect-bootstrap '* && " $binding_rule " == *' Deny '* ]] || {
    echo 'Platform bootstrap admission must fail closed and deny violations.' >&2; exit 1;
  }
  bootstrap_config=$(kubectl -n platform get configmap platform-bootstrap --ignore-not-found -o json) || {
    echo 'Cannot inspect existing platform administrator configuration.' >&2; exit 1;
  }
  if [[ -n $bootstrap_config ]]; then
    administrator_uid=$(python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("data", {}).get("administratorSubject", "") if d.get("immutable") is True else "")' <<<"$bootstrap_config") || exit 1
    [[ $administrator_uid =~ ^[0-9a-f]{64}$ ]] || { echo 'Existing platform bootstrap configuration is invalid or mutable; recover it explicitly.' >&2; exit 1; }
    echo 'Platform administrator identity is already configured; existing identity was preserved.'
    exit 0
  fi
  [[ -t 0 ]] || { echo 'A terminal is required to configure the platform administrator.' >&2; exit 1; }
  echo 'Enter the verified authentik UID of the platform administrator.'
  read -r -p 'Authentik UID (64 lowercase hexadecimal characters): ' administrator_uid
  [[ $administrator_uid =~ ^[0-9a-f]{64}$ ]] || { echo 'Invalid authentik UID.' >&2; exit 1; }
  printf '{"apiVersion":"v1","kind":"ConfigMap","metadata":{"name":"platform-bootstrap","namespace":"platform"},"immutable":true,"data":{"administratorSubject":"%s"}}' "$administrator_uid" | kubectl create -f - >/dev/null
  echo 'Platform administrator identity configured.'

  exit 0
fi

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
if [[ -z $marker ]]; then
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
  kubectl create namespace platform --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  kubectl -n platform create configmap home-platform-fresh-install >/dev/null
elif helm status home-platform --namespace platform -o json 2>/dev/null | python3 -c 'import json,sys; sys.exit(json.load(sys.stdin)["info"]["status"] != "deployed")' 2>/dev/null; then
  verify_platform
  echo 'Home Platform is installed; use the documented upgrade procedure for changes.'
  exit 0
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
  --set tailscaleOperator.enabled=true --wait --timeout 10m
verify_platform
echo 'Platform and Tailscale operator deployments rolled out; verify the operator node in the Tailscale console.'
echo "Back up $credentials securely outside this server; it contains administrator credentials."
