#!/usr/bin/env bash
# Run on the managed Debian host after installing Atlas with metrics enabled.
set -Eeuo pipefail
[[ $EUID -eq 0 ]] || {
  echo 'Run as root.' >&2
  exit 1
}
if [[ $# == 1 && $1 == --disable ]]; then
  systemctl disable --now atlas-host-metrics.timer
  systemctl stop atlas-host-metrics.service atlas-host-token.service
  exit 0
fi
[[ $# == 0 ]] || {
  echo 'Usage: sudo bash scripts/metrics/install.sh [--disable]' >&2
  exit 1
}
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
[[ -s /var/lib/rancher/k3s/server/tls/server-ca.crt ]]
/usr/local/bin/kubectl --kubeconfig=/etc/rancher/k3s/k3s.yaml -n platform get \
  configmap/atlas-host-metrics serviceaccount/atlas-host-publisher -o name
install -d -m 0755 /usr/local/lib/atlas-host-metrics
install -m 0644 host_metrics.py /usr/local/lib/atlas-host-metrics/
install -m 0644 atlas-host-token.service atlas-host-metrics.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl start atlas-host-metrics.service
systemctl enable --now atlas-host-metrics.timer
