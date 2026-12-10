#!/usr/bin/env bash
# Required variable: TAILSCALE_API_TOKEN (prompted securely at runtime).
# Run as root from a checkout on the initialized Debian server.
set -Eeuo pipefail
umask 077

[[ $EUID -eq 0 ]] || { echo 'Run as root (sudo bash scripts/setup-home-platform.sh).' >&2; exit 1; }
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
. "$SCRIPT_DIR/k3s-encryption-check.sh"
CHART_DIR=$(cd -- "$SCRIPT_DIR/../helm/home-platform" && pwd)
[[ -r "$SCRIPT_DIR/tailscale-bootstrap.py" ]] || { echo 'Tailscale bootstrap script missing.' >&2; exit 1; }
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
[[ -r $KUBECONFIG ]] || { echo 'K3s kubeconfig missing; initialize the server first.' >&2; exit 1; }
for executable in helm kubectl k3s openssl python3; do
  command -v "$executable" >/dev/null || { echo "Missing $executable; initialize the server first." >&2; exit 1; }
done
require_k3s_secretbox
kubectl get nodes >/dev/null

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

helm upgrade --install home-platform "$CHART_DIR" --namespace platform \
  --set tailscaleOperator.enabled=true --wait --timeout 10m
verify_platform
echo 'Platform and Tailscale operator deployments rolled out; verify the operator node in the Tailscale console.'
echo "Back up $credentials securely outside this server; it contains administrator credentials."
