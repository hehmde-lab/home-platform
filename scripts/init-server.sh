#!/usr/bin/env bash
# Required variables: none. Run as root on a clean Debian 13 Linux server.
set -Eeuo pipefail
umask 077

PINNED_K3S_VERSION='v1.36.1+k3s1'
HELM_VERSION='v4.3.2'

[[ $EUID -eq 0 ]] || { echo 'Run as root (sudo bash scripts/init-server.sh).' >&2; exit 1; }
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
. "$SCRIPT_DIR/k3s-encryption-check.sh"
# This is a fresh-install procedure, never an in-place encryption migration.
if command -v k3s >/dev/null || [[ -e /etc/rancher/k3s || -e /var/lib/rancher/k3s || -e /etc/systemd/system/k3s.service ]]; then
  echo 'Existing K3s installation or data detected; use the documented migration or recovery procedure.' >&2
  exit 1
fi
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
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get upgrade -y
apt-get install -y ca-certificates curl openssl python3 tar
install -d -m 0755 /var/lib/platform/mysql /var/lib/platform/silo

# Only enable scheduled trim when the filesystem accepts a real discard.
if fstrim / >/dev/null 2>&1; then
  systemctl enable --now fstrim.timer
else
  echo 'Discard unavailable; fstrim timer was not enabled.' >&2
fi

curl -fsSL https://get.k3s.io | INSTALL_K3S_VERSION="$PINNED_K3S_VERSION" \
  sh -s - server --write-kubeconfig-mode 0600 --tls-san "$(hostname -f)" \
  --secrets-encryption --secrets-encryption-provider secretbox
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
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
