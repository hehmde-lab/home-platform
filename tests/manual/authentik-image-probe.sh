#!/usr/bin/env bash
# Disposable image-only authentik probe. Run on the Pi as root; no platform release changes.
set -Eeuo pipefail
umask 077
[[ $EUID -eq 0 ]] || { echo 'Run on the Pi as root.' >&2; exit 1; }
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
[[ -r $KUBECONFIG ]] || { echo 'K3s kubeconfig missing.' >&2; exit 1; }
for executable in kubectl openssl python3; do command -v "$executable" >/dev/null || exit 1; done
suffix=$(openssl rand -hex 6)
namespace="platform-auth-test-$suffix"
[[ $namespace =~ ^platform-auth-test-[0-9a-f]{12}$ ]] || exit 1
work=$(mktemp -d /tmp/platform-auth-probe.XXXXXXXX)
[[ $work == /tmp/platform-auth-probe.* && ! -L $work ]] || exit 1
namespace_uid=''
echo "Disposable test namespace: $namespace"
cleanup() {
  local result=$? current_uid label
  trap - EXIT
  if [[ -n $namespace_uid ]]; then
    current_uid=$(kubectl get namespace "$namespace" -o jsonpath='{.metadata.uid}' 2>/dev/null || true)
    label=$(kubectl get namespace "$namespace" -o jsonpath='{.metadata.labels.hehmde\.dev/disposable-test}' 2>/dev/null || true)
    if [[ $current_uid == "$namespace_uid" && $label == 'true' ]]; then
      if ! kubectl delete namespace "$namespace" --wait=true --timeout=120s >/dev/null 2>&1; then
        echo "Test namespace cleanup failed: $namespace" >&2
        result=1
      fi
    elif [[ -n $current_uid ]]; then
      echo "Test namespace identity changed; it was not deleted: $namespace" >&2
      result=1
    fi
  fi
  if [[ $work == /tmp/platform-auth-probe.* && -d $work && ! -L $work ]]; then rm -rf -- "$work"; fi
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
if [[ -n $(kubectl get namespace "$namespace" --ignore-not-found -o name) ]]; then echo 'Test namespace already exists.' >&2; exit 1; fi
namespace_uid=$(printf '{"apiVersion":"v1","kind":"Namespace","metadata":{"name":"%s","labels":{"hehmde.dev/disposable-test":"true"}}}' "$namespace" | kubectl create -f - -o jsonpath='{.metadata.uid}')
[[ $namespace_uid =~ ^[0-9a-f-]{36}$ ]] || { echo "Cannot verify test namespace identity: $namespace" >&2; exit 1; }
openssl rand -hex 32 | tr -d '\n' > "$work/postgres-password"
openssl rand -hex 32 | tr -d '\n' > "$work/secret-key"
openssl rand -hex 24 | tr -d '\n' > "$work/password"
python3 - "$work" <<'PY'
import base64, hashlib, pathlib, secrets, sys
p = pathlib.Path(sys.argv[1])
password = (p / 'password').read_text().strip()
salt = secrets.token_hex(16)
digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 1000000)
(p / 'password-hash').write_text('pbkdf2_sha256$1000000$' + salt + '$' + base64.b64encode(digest).decode())
PY
kubectl -n "$namespace" create secret generic probe-credentials --from-file=postgres-password="$work/postgres-password" --from-file=secret-key="$work/secret-key" --from-file=bootstrap-password-hash="$work/password-hash" --from-file=probe-password="$work/password" >/dev/null
cat <<'YAML' | kubectl -n "$namespace" apply -f - >/dev/null
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: { name: probe-ingress }
spec:
  podSelector: {}
  policyTypes: [Ingress]
  ingress: [{ from: [{ podSelector: {} }] }]
---
apiVersion: v1
kind: Service
metadata: { name: postgres }
spec: { selector: { app: postgres }, ports: [{ port: 5432, targetPort: 5432 }] }
---
apiVersion: apps/v1
kind: Deployment
metadata: { name: postgres }
spec:
  replicas: 1
  selector: { matchLabels: { app: postgres } }
  template:
    metadata: { labels: { app: postgres } }
    spec:
      automountServiceAccountToken: false
      securityContext: { fsGroup: 999 }
      containers:
        - name: postgres
          image: postgres:17.11@sha256:f998bd5067cabb2b023800c6fbf04f24bd22fbb7f8430cfd8c8503a6c3834777
          env:
            - { name: POSTGRES_DB, value: authentik }
            - { name: POSTGRES_USER, value: authentik }
            - { name: PGDATA, value: /var/lib/postgresql/data/pgdata }
            - { name: POSTGRES_PASSWORD, valueFrom: { secretKeyRef: { name: probe-credentials, key: postgres-password } } }
          volumeMounts: [{ name: data, mountPath: /var/lib/postgresql/data }]
          readinessProbe: { exec: { command: [pg_isready, -U, authentik, -d, authentik] }, periodSeconds: 10 }
          securityContext: { runAsNonRoot: true, runAsUser: 999, allowPrivilegeEscalation: false, capabilities: { drop: [ALL] }, seccompProfile: { type: RuntimeDefault } }
          resources: { requests: { cpu: 100m, memory: 256Mi }, limits: { memory: 1Gi } }
      volumes: [{ name: data, emptyDir: {} }]
---
apiVersion: apps/v1
kind: Deployment
metadata: { name: authentik-worker }
spec:
  replicas: 1
  selector: { matchLabels: { app: authentik-worker } }
  template:
    metadata: { labels: { app: authentik-worker } }
    spec:
      automountServiceAccountToken: false
      containers:
        - name: authentik
          image: ghcr.io/goauthentik/server:2026.8.5@sha256:c0ce79a3fc4533045bfd203254d0c2f71a871d8607a3412f181da247b542e3a1
          args: [worker]
          env:
            - { name: AUTHENTIK_POSTGRESQL__HOST, value: postgres }
            - { name: AUTHENTIK_POSTGRESQL__NAME, value: authentik }
            - { name: AUTHENTIK_POSTGRESQL__USER, value: authentik }
            - { name: AUTHENTIK_WEB__BASE_URL, value: 'https://integration.invalid' }
            - { name: AUTHENTIK_POSTGRESQL__PASSWORD, valueFrom: { secretKeyRef: { name: probe-credentials, key: postgres-password } } }
            - { name: AUTHENTIK_SECRET_KEY, valueFrom: { secretKeyRef: { name: probe-credentials, key: secret-key } } }
            - { name: AUTHENTIK_BOOTSTRAP_PASSWORD_HASH, valueFrom: { secretKeyRef: { name: probe-credentials, key: bootstrap-password-hash } } }
            - { name: AUTH_TEST_PASSWORD, valueFrom: { secretKeyRef: { name: probe-credentials, key: probe-password } } }
          readinessProbe: { exec: { command: [ak, healthcheck] }, periodSeconds: 20 }
          securityContext: { runAsNonRoot: true, runAsUser: 1000, allowPrivilegeEscalation: false, capabilities: { drop: [ALL] }, seccompProfile: { type: RuntimeDefault } }
          resources: { requests: { cpu: 100m, memory: 256Mi }, limits: { memory: 1Gi } }
---
apiVersion: apps/v1
kind: Deployment
metadata: { name: authentik-server }
spec:
  replicas: 1
  selector: { matchLabels: { app: authentik-server } }
  template:
    metadata: { labels: { app: authentik-server } }
    spec:
      automountServiceAccountToken: false
      containers:
        - name: authentik
          image: ghcr.io/goauthentik/server:2026.8.5@sha256:c0ce79a3fc4533045bfd203254d0c2f71a871d8607a3412f181da247b542e3a1
          args: [server]
          env:
            - { name: AUTHENTIK_POSTGRESQL__HOST, value: postgres }
            - { name: AUTHENTIK_POSTGRESQL__NAME, value: authentik }
            - { name: AUTHENTIK_POSTGRESQL__USER, value: authentik }
            - { name: AUTHENTIK_WEB__BASE_URL, value: 'https://integration.invalid' }
            - { name: AUTHENTIK_POSTGRESQL__PASSWORD, valueFrom: { secretKeyRef: { name: probe-credentials, key: postgres-password } } }
            - { name: AUTHENTIK_SECRET_KEY, valueFrom: { secretKeyRef: { name: probe-credentials, key: secret-key } } }
          ports: [{ name: http, containerPort: 9000 }]
          readinessProbe: { httpGet: { path: /-/health/ready/, port: http }, periodSeconds: 10 }
          securityContext: { runAsNonRoot: true, runAsUser: 1000, allowPrivilegeEscalation: false, capabilities: { drop: [ALL] }, seccompProfile: { type: RuntimeDefault } }
          resources: { requests: { cpu: 100m, memory: 256Mi }, limits: { memory: 1Gi } }
YAML
for name in postgres authentik-worker authentik-server; do
  if ! kubectl -n "$namespace" rollout status "deployment/$name" --timeout=8m; then
    kubectl -n "$namespace" get pods -o wide >&2 || true
    exit 1
  fi
done
probe='import os,re; from authentik.core.models import User; u=User.objects.get(username="akadmin"); print("AUTHENTIK_PROBE_OK" if re.fullmatch("[0-9a-f]{64}",u.uid) and u.check_password(os.environ["AUTH_TEST_PASSWORD"]) else "AUTHENTIK_PROBE_FAILED")'
output=$(kubectl -n "$namespace" exec deployment/authentik-worker -c authentik -- ak shell -c "$probe" 2>"$work/probe-error")
[[ $output == *AUTHENTIK_PROBE_OK* ]] || { echo 'Authentik bootstrap verification failed.' >&2; exit 1; }
echo 'Disposable authentik/Postgres image bootstrap verified.'
