#!/usr/bin/env bash
# Required variables: none. Run as root on Debian 13 Linux.
set -Eeuo pipefail
umask 077

PINNED_K3S_VERSION='v1.36.1+k3s1'
HELM_VERSION='v4.3.2'
required_packages=(ca-certificates curl gh openssl python3 tar)

[[ $EUID -eq 0 ]] || {
  echo 'Run as root (sudo bash scripts/init-server.sh).' >&2
  exit 1
}
backup=false
if (($#)); then
  if [[ $# != 4 || $1 != --backup-drive || $3 != --confirm-backup-wipe ||
    $2 != /dev/disk/by-id/?* || $4 != "${2##*/}":?* ]]; then
    echo 'Usage: sudo bash scripts/init-server.sh [--backup-drive /dev/disk/by-id/ID --confirm-backup-wipe ID:BYTES]' >&2
    exit 1
  fi
  [[ ! -e /etc/home-platform/backup ]] || {
    echo 'Backup configuration exists. Rerun without erase arguments or recover it first.' >&2
    exit 1
  }
  backup=true
elif [[ -e /etc/home-platform/backup ]]; then
  backup=true
fi
if [[ $backup == true ]]; then
  required_packages+=(cryptsetup e2fsprogs fuse3 libfuse2t64 python3-fusepy restic smartmontools sqlite3 util-linux)
fi
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
if [[ $backup == true ]]; then
  for script in backup-volume backup-watch backup-run backup_export; do
    [[ -s "$SCRIPT_DIR/$script.py" ]] || {
      echo "Missing $script.py. Copy the complete scripts directory." >&2
      exit 1
    }
  done
fi
. "$SCRIPT_DIR/k3s-encryption-check.sh"
for variable in ${!K3S_@} ${!INSTALL_K3S_@}; do
  echo "Unexpected K3s environment override: $variable; use a clean fresh-install environment." >&2
  exit 1
done
[[ -r /etc/os-release ]] || {
  echo 'Cannot identify Linux distribution.' >&2
  exit 1
}
. /etc/os-release
[[ ${ID:-} == debian && ${VERSION_ID:-} == 13 ]] || {
  echo 'Debian 13 (trixie) is required.' >&2
  exit 1
}
case $(uname -m) in
aarch64)
  arch=arm64
  helm_sha256=df31cb61680ef728f82c770e5280dd565617bee6b039d37e85c677288be4bbb0
  ;;
x86_64)
  arch=amd64
  helm_sha256=d1c0278d46beab79582d7e50f5b3dc206944ba8e577cde618513fd07daa53983
  ;;
*)
  echo 'Supported architectures: x86_64 and aarch64.' >&2
  exit 1
  ;;
esac

[[ ! -L /var/lib/platform ]] || {
  echo 'Platform storage is a symlink; refusing initialization.' >&2
  exit 1
}
for path in /var/lib/platform/postgres /var/lib/platform/silo; do
  [[ ! -L $path ]] || {
    echo "Refusing symlink: $path" >&2
    exit 1
  }
done
if command -v k3s >/dev/null; then
  # Never silently upgrade or migrate an existing datastore or encryption keys.
  if [[ $(k3s --version | head -n 1) != "k3s version $PINNED_K3S_VERSION "* ]]; then
    echo 'Existing K3s version does not match the pinned version; use the documented upgrade procedure.' >&2
    exit 1
  fi
  [[ -r /etc/rancher/k3s/k3s.yaml ]] || {
    echo 'Existing K3s kubeconfig is missing; use the documented recovery procedure.' >&2
    exit 1
  }
  require_k3s_secretbox
  missing_packages=()
  for package in "${required_packages[@]}"; do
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
  apt-get install -y "${required_packages[@]}"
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
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
for ((attempt = 0; attempt < 60; attempt++)); do
  kubectl get node "$(hostname)" -o name >/dev/null 2>&1 && break
  sleep 5
done
kubectl get node "$(hostname)" -o name >/dev/null
kubectl wait --for=condition=Ready node/"$(hostname)" --timeout=5m
require_k3s_secretbox

# A missing data directory may indicate lost storage. Check both services
# before creating either directory or marking this node available for storage.
require_storage_absent() {
  local resource=$1 existing
  shift
  if ! existing=$(kubectl "$@" get "$resource" --ignore-not-found -o name); then
    echo "Cannot inspect $resource; refusing to create a data directory." >&2
    exit 1
  fi
  if [[ -n $existing ]]; then
    echo "$resource exists but its data directory is missing; recover it first." >&2
    exit 1
  fi
}
missing_paths=()
for service in postgres silo; do
  path=/var/lib/platform/$service
  [[ -d $path ]] && continue
  require_storage_absent "pv/platform-$service-data"
  require_storage_absent "pvc/platform-$service-data" -n platform
  missing_paths+=("$path")
done
for path in "${missing_paths[@]}"; do
  [[ ! -L /var/lib/platform && ! -L $path ]] || {
    echo "Unsafe storage path: $path" >&2
    exit 1
  }
  if [[ $path == /var/lib/platform/postgres ]]; then
    install -d -m 0700 -o 999 -g 999 "$path"
  else
    install -d -m 0755 "$path"
  fi
done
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
if [[ $backup == true ]]; then
  dpkg --compare-versions "$(dpkg-query -W -f='${Version}' restic)" ge 0.18.0 || {
    echo 'Restic 0.18.0 or later is required.' >&2
    exit 1
  }
  # Only enrollment installs here. Keep the current runner until managed setup
  # verifies that its replacement has a compatible live export template.
  if (($#)); then
    python3 "$SCRIPT_DIR/backup-volume.py" install "$@"
  else
    python3 "$SCRIPT_DIR/backup-volume.py" check
  fi
fi
echo 'Server initialization complete.'
