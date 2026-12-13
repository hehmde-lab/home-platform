#!/usr/bin/env bash
# Required variables: none. Run as root on Debian 13 Linux.
set -Eeuo pipefail
umask 077

PINNED_K3S_VERSION='v1.36.1+k3s1'
HELM_VERSION='v4.3.2'

[[ $EUID -eq 0 ]] || { echo 'Run as root (sudo bash scripts/init-server.sh).' >&2; exit 1; }
erase=false
case "${1:-}" in
  '') [[ $# -eq 0 ]] || { echo 'Unexpected arguments.' >&2; exit 1; } ;;
  --erase) [[ $# -eq 1 ]] || { echo 'Unexpected arguments.' >&2; exit 1; }; erase=true ;;
  *) echo 'Usage: sudo bash scripts/init-server.sh [--erase]' >&2; exit 1 ;;
esac
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
. "$SCRIPT_DIR/k3s-encryption-check.sh"
for variable in ${!K3S_@} ${!INSTALL_K3S_@}; do
  echo "Unexpected K3s environment override: $variable; use a clean fresh-install environment." >&2
  exit 1
done
[[ -r /etc/os-release ]] || { echo 'Cannot identify Linux distribution.' >&2; exit 1; }
. /etc/os-release
[[ ${ID:-} == debian && ${VERSION_ID:-} == 13 ]] || {
  echo 'Debian 13 (trixie) is required.' >&2; exit 1;
}
case $(uname -m) in
  aarch64) arch=arm64; helm_sha256=df31cb61680ef728f82c770e5280dd565617bee6b039d37e85c677288be4bbb0 ;;
  x86_64) arch=amd64; helm_sha256=d1c0278d46beab79582d7e50f5b3dc206944ba8e577cde618513fd07daa53983 ;;
  *) echo 'Supported architectures: x86_64 and aarch64.' >&2; exit 1 ;;
esac

if $erase; then
  # This explicit mode is destructive; ordinary reruns preserve all state.
  for executable in curl findmnt awk; do
    command -v "$executable" >/dev/null || { echo "Missing prerequisite: $executable" >&2; exit 1; }
  done
  if [[ ! -x /usr/local/bin/k3s-uninstall.sh ]] &&
     { command -v k3s >/dev/null || [[ -e /etc/rancher/k3s || -e /var/lib/rancher/k3s || -e /etc/systemd/system/k3s.service ]]; }; then
    echo 'K3s remnants exist without an uninstaller; use the documented recovery procedure.' >&2; exit 1
  fi
  [[ ! -L /var/lib/platform ]] || { echo 'Platform storage is a symlink; refusing reset.' >&2; exit 1; }
  mounts=$(findmnt -rn -o TARGET) || { echo 'Cannot inspect mounts; refusing reset.' >&2; exit 1; }
  for path in /var/lib/platform/mysql /var/lib/platform/silo /var/lib/platform/minio /var/lib/platform/authentik-postgres /root/home-platform-credentials; do
    [[ ! -L $path ]] || { echo "Refusing symlink: $path" >&2; exit 1; }
    if awk -v dir="$path" '$0 == dir || index($0, dir "/") == 1 {found=1} END {exit !found}' <<<"$mounts"; then
      echo "Refusing mounted storage under $path" >&2; exit 1
    fi
  done
  curl -fsSL --max-time 30 -o /dev/null https://get.k3s.io
  curl -fsSL --max-time 120 -o /dev/null "https://get.helm.sh/helm-${HELM_VERSION}-linux-${arch}.tar.gz"
  echo 'Removing K3s and platform data as explicitly requested...'
  if [[ -x /usr/local/bin/k3s-uninstall.sh ]]; then
    env -u K3S_DATA_DIR /usr/local/bin/k3s-uninstall.sh
  fi
  if command -v k3s >/dev/null || [[ -e /etc/rancher/k3s || -e /var/lib/rancher/k3s || -e /etc/systemd/system/k3s.service ]]; then
    echo 'K3s removal is incomplete; platform data was not erased.' >&2; exit 1
  fi
  rm -rf -- /var/lib/platform/mysql /var/lib/platform/silo /var/lib/platform/minio \
    /var/lib/platform/authentik-postgres /root/home-platform-credentials
fi

[[ ! -L /var/lib/platform ]] || { echo 'Platform storage is a symlink; refusing initialization.' >&2; exit 1; }
for path in /var/lib/platform/mysql /var/lib/platform/silo; do
  [[ ! -L $path ]] || { echo "Refusing symlink: $path" >&2; exit 1; }
done
if command -v k3s >/dev/null; then
  # Never silently upgrade or migrate an existing datastore or encryption keys.
  if [[ $(k3s --version | head -n 1) != "k3s version $PINNED_K3S_VERSION "* ]]; then
    echo 'Existing K3s version does not match the pinned version; use the documented upgrade procedure.' >&2
    exit 1
  fi
  [[ -r /etc/rancher/k3s/k3s.yaml ]] || {
    echo 'Existing K3s kubeconfig is missing; use the documented recovery procedure.' >&2; exit 1;
  }
  require_k3s_secretbox
  missing_packages=()
  for package in ca-certificates curl openssl python3 tar; do
    if [[ $(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || true) != 'install ok installed' ]]; then
      missing_packages+=("$package")
    fi
  done
  if ((${#missing_packages[@]})); then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y "${missing_packages[@]}"
  fi
else
  if [[ -e /etc/rancher/k3s || -e /var/lib/rancher/k3s || -e /etc/systemd/system/k3s.service ]]; then
    echo 'K3s data or configuration exists without K3s; use the documented recovery procedure.' >&2
    exit 1
  fi
  export DEBIAN_FRONTEND=noninteractive
  apt-get update
  apt-get upgrade -y
  apt-get install -y ca-certificates curl openssl python3 tar
  for path in /var/lib/platform/mysql /var/lib/platform/silo; do
    [[ ! -L $path ]] || { echo "Refusing symlink: $path" >&2; exit 1; }
    [[ -d $path ]] || install -d -m 0755 "$path"
  done

  # Only enable scheduled trim when the filesystem accepts a real discard.
  if fstrim / >/dev/null 2>&1; then
    systemctl enable --now fstrim.timer
  else
    echo 'Discard unavailable; fstrim timer was not enabled.' >&2
  fi

  curl -fsSL https://get.k3s.io | INSTALL_K3S_VERSION="$PINNED_K3S_VERSION" \
    sh -s - server --write-kubeconfig-mode 0600 --tls-san "$(hostname -f)" \
    --secrets-encryption --secrets-encryption-provider secretbox
fi
for path in /var/lib/platform/mysql /var/lib/platform/silo; do
  [[ ! -L $path ]] || { echo "Refusing symlink: $path" >&2; exit 1; }
  [[ -d $path ]] || install -d -m 0755 "$path"
done
# Create a new identity data directory without altering any existing directory.
authentik_data=/var/lib/platform/authentik-postgres
[[ ! -L $authentik_data ]] || { echo "Refusing symlink: $authentik_data" >&2; exit 1; }
if [[ ! -d $authentik_data ]]; then
  install -d -m 0700 -o 999 -g 999 "$authentik_data"
fi
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
for ((attempt=0; attempt<60; attempt++)); do
  kubectl get node "$(hostname)" -o name >/dev/null 2>&1 && break
  sleep 5
done
kubectl get node "$(hostname)" -o name >/dev/null
kubectl wait --for=condition=Ready node/"$(hostname)" --timeout=5m
require_k3s_secretbox
kubectl label node "$(hostname)" home-platform/storage=true --overwrite

if ! command -v helm >/dev/null || [[ $(helm version --short) != "$HELM_VERSION"* ]]; then
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  archive="helm-${HELM_VERSION}-linux-${arch}.tar.gz"
  curl -fsSL "https://get.helm.sh/$archive" -o "$work/$archive"
  printf '%s  %s\n' "$helm_sha256" "$work/$archive" | sha256sum -c -
  tar -xzf "$work/$archive" -C "$work" "linux-$arch/helm"
  install -m 0755 "$work/linux-$arch/helm" /usr/local/bin/helm
fi
echo 'Server initialization complete. Run scripts/setup-home-platform.sh next.'
