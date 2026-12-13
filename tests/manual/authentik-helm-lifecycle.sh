#!/usr/bin/env bash
# Exercise real Helm ownership and rollback using isolated copies of the identity templates.
set -Eeuo pipefail
umask 077
[[ $EUID -eq 0 && -n ${LIFECYCLE_INPUT_B64:-} ]] || exit 1
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
suffix=$(openssl rand -hex 6)
namespace="platform-auth-helm-$suffix"
policy="probe-helm-$suffix"
[[ $namespace =~ ^platform-auth-helm-[0-9a-f]{12}$ && $policy =~ ^probe-helm-[0-9a-f]{12}$ ]] || exit 1
work=$(mktemp -d /tmp/platform-helm-probe.XXXXXXXX)
[[ $work == /tmp/platform-helm-probe.* && ! -L $work ]] || exit 1
namespace_uid=''
policy_uid=''
binding_uid=''
cleanup() {
  local result=$? actual owner kind expected
  trap - EXIT
  # Only delete the two uniquely named policies when their namespace marker matches.
  for kind in validatingadmissionpolicybinding validatingadmissionpolicy; do
    if [[ $kind == validatingadmissionpolicybinding ]]; then expected=$binding_uid; else expected=$policy_uid; fi
    actual=$(kubectl get "$kind" "$policy" -o jsonpath='{.metadata.uid}' 2>/dev/null || true)
    owner=$(kubectl get "$kind" "$policy" -o jsonpath='{.metadata.annotations.meta\.helm\.sh/release-namespace}' 2>/dev/null || true)
    if [[ -n $actual && $owner == "$namespace" && -n $expected && $actual == "$expected" ]]; then
      kubectl delete "$kind" "$policy" --wait=true --timeout=60s >/dev/null 2>&1 || result=1
    elif [[ -n $actual ]]; then echo "Unexpected lifecycle policy identity; not deleted: $kind/$policy" >&2; result=1; fi
  done
  if [[ -n $namespace_uid ]]; then
    actual=$(kubectl get namespace "$namespace" -o jsonpath='{.metadata.uid}' 2>/dev/null || true)
    owner=$(kubectl get namespace "$namespace" -o jsonpath='{.metadata.labels.hehmde\.dev/disposable-test}' 2>/dev/null || true)
    if [[ $actual == "$namespace_uid" && $owner == true ]]; then
      kubectl delete namespace "$namespace" --wait=true --timeout=180s >/dev/null 2>&1 || result=1
    elif [[ -n $actual ]]; then echo "Unexpected lifecycle namespace identity; not deleted: $namespace" >&2; result=1; fi
  fi
  if [[ $work == /tmp/platform-helm-probe.* && -d $work && ! -L $work ]]; then rm -rf -- "$work"; fi
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
[[ -z $(kubectl get namespace "$namespace" --ignore-not-found -o name) ]] || exit 1
[[ -z $(kubectl get validatingadmissionpolicy "$policy" --ignore-not-found -o name) ]] || exit 1
[[ -z $(kubectl get validatingadmissionpolicybinding "$policy" --ignore-not-found -o name) ]] || exit 1
namespace_uid=$(printf '{"apiVersion":"v1","kind":"Namespace","metadata":{"name":"%s","labels":{"hehmde.dev/disposable-test":"true"}}}' "$namespace" | kubectl create -f - -o jsonpath='{.metadata.uid}')
[[ $namespace_uid =~ ^[0-9a-f-]{36}$ ]] || exit 1
echo "Disposable Helm lifecycle namespace: $namespace"
export LIFECYCLE_NAMESPACE="$namespace" LIFECYCLE_POLICY="$policy" LIFECYCLE_WORK="$work"
python3 <<'PY'
import base64,json,os,pathlib
source=json.loads(base64.b64decode(os.environ['LIFECYCLE_INPUT_B64']))
assert set(source)=={'Chart.yaml','values.yaml','platform-bootstrap-admission.yaml','platform-bootstrap-configmap.yaml'}
ns=os.environ['LIFECYCLE_NAMESPACE']; policy=os.environ['LIFECYCLE_POLICY']; chart=pathlib.Path(os.environ['LIFECYCLE_WORK'])/'chart'
(chart/'templates').mkdir(parents=True)
for name in ('Chart.yaml','values.yaml'):
    (chart/name).write_text(source[name])
for name in ('platform-bootstrap-admission.yaml','platform-bootstrap-configmap.yaml'):
    text=source[name].replace('platform-protect-bootstrap',policy)
    text=text.replace('"platform"', '"'+ns+'"').replace('namespace: platform', 'namespace: '+ns)
    text=text.replace('system:serviceaccount:platform:', 'system:serviceaccount:'+ns+':')
    text=text.replace("request.namespace == 'platform'", "request.namespace == '"+ns+"'")
    text=text.replace("release-namespace'] == 'platform'", "release-namespace'] == '"+ns+"'")
    if name=='platform-bootstrap-admission.yaml':
        marker='expression: "(request.operation == '
        assert text.count(marker)==1
        text=text.replace(marker,'expression: "request.namespace == \'%s\' && (request.operation == ' % ns,1)
    (chart/'templates'/name).write_text(text)
PY
chart="$work/chart"
install_status=0
helm upgrade --install home-platform "$chart" --namespace "$namespace" --set identity.authentik.enabled=true --set identity.authentik.bootstrap.automated=true >/dev/null || install_status=$?
policy_uid=$(kubectl get validatingadmissionpolicy "$policy" -o jsonpath='{.metadata.uid}' 2>/dev/null || true)
binding_uid=$(kubectl get validatingadmissionpolicybinding "$policy" -o jsonpath='{.metadata.uid}' 2>/dev/null || true)
[[ $install_status == 0 ]] || exit "$install_status"
[[ $policy_uid =~ ^[0-9a-f-]{36}$ && $binding_uid =~ ^[0-9a-f-]{36}$ ]] || exit 1
kubectl -n "$namespace" create serviceaccount platform-authentik-bootstrap >/dev/null
kubectl -n "$namespace" create role probe-bootstrap --verb=create --resource=configmaps >/dev/null
kubectl -n "$namespace" create rolebinding probe-bootstrap --role=probe-bootstrap --serviceaccount="$namespace:platform-authentik-bootstrap" >/dev/null
subject=$(printf '%064d' 0 | tr 0 a)
printf '{"apiVersion":"v1","kind":"ConfigMap","metadata":{"name":"platform-bootstrap","namespace":"%s","labels":{"app.kubernetes.io/managed-by":"Helm"},"annotations":{"meta.helm.sh/release-name":"home-platform","meta.helm.sh/release-namespace":"%s","helm.sh/resource-policy":"keep"}},"immutable":true,"data":{"administratorSubject":"%s"}}' "$namespace" "$namespace" "$subject" |
  kubectl --as="system:serviceaccount:$namespace:platform-authentik-bootstrap" -n "$namespace" create -f - >/dev/null
uid=$(kubectl -n "$namespace" get configmap platform-bootstrap -o jsonpath='{.metadata.uid}')
[[ $uid =~ ^[0-9a-f-]{36}$ ]] || exit 1
helm upgrade home-platform "$chart" --namespace "$namespace" --set identity.authentik.enabled=true --set identity.authentik.bootstrap.automated=true >/dev/null
[[ $(kubectl -n "$namespace" get configmap platform-bootstrap -o jsonpath='{.metadata.uid}') == "$uid" ]] || exit 1
helm rollback home-platform 1 --namespace "$namespace" --wait --timeout 90s >/dev/null
[[ $(kubectl -n "$namespace" get configmap platform-bootstrap -o jsonpath='{.metadata.uid}') == "$uid" ]] || exit 1
helm upgrade home-platform "$chart" --namespace "$namespace" --set identity.authentik.enabled=true --set identity.authentik.bootstrap.automated=true >/dev/null
[[ $(kubectl -n "$namespace" get configmap platform-bootstrap -o jsonpath='{.metadata.uid}') == "$uid" ]] || exit 1
echo 'Real Helm install, bootstrap adoption, rollback retention and re-upgrade preserved the immutable identity.'
