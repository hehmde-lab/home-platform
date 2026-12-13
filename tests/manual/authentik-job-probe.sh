#!/usr/bin/env bash
# Isolated test of rendered authentik bootstrap Job. Run on the Pi as root.
set -Eeuo pipefail
umask 077
[[ $EUID -eq 0 ]] || exit 1
[[ -n ${PROBE_RENDER_B64:-} ]] || { echo 'Rendered probe input missing.' >&2; exit 1; }
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
suffix=$(openssl rand -hex 6)
namespace="platform-auth-job-$suffix"
[[ $namespace =~ ^platform-auth-job-[0-9a-f]{12}$ ]] || exit 1
work=$(mktemp -d /tmp/platform-auth-job.XXXXXXXX)
[[ $work == /tmp/platform-auth-job.* && ! -L $work ]] || exit 1
namespace_uid=''
echo "Disposable Job test namespace: $namespace"
cleanup() {
  local result=$? kind name expected actual owner current_uid pv pv_namespace
  trap - EXIT
  if [[ -f $work/objects ]]; then
    while IFS=' ' read -r kind name expected; do
      [[ $name == "probe-$suffix-"* && $expected =~ ^[0-9a-f-]{36}$ ]] || { result=1; continue; }
      actual=$(kubectl get "$kind" "$name" -o jsonpath='{.metadata.uid}' 2>/dev/null || true)
      owner=$(kubectl get "$kind" "$name" -o jsonpath='{.metadata.annotations.hehmde\.dev/probe-namespace}' 2>/dev/null || true)
      if [[ $actual == "$expected" && $owner == "$namespace" ]]; then
        kubectl delete "$kind" "$name" --wait=true --timeout=60s >/dev/null 2>&1 || result=1
      elif [[ -n $actual ]]; then
        echo "Probe policy identity changed; not deleted: $kind/$name" >&2; result=1
      fi
    done < "$work/objects"
  fi
  if [[ -n $namespace_uid ]]; then
    pv=$(kubectl -n "$namespace" get pvc platform-postgres-data -o jsonpath='{.spec.volumeName}' 2>/dev/null || true)
    pv_namespace=''
    if [[ -n $pv ]]; then pv_namespace=$(kubectl get pv "$pv" -o jsonpath='{.spec.claimRef.namespace}' 2>/dev/null || true); fi
    current_uid=$(kubectl get namespace "$namespace" -o jsonpath='{.metadata.uid}' 2>/dev/null || true)
    owner=$(kubectl get namespace "$namespace" -o jsonpath='{.metadata.labels.hehmde\.dev/disposable-test}' 2>/dev/null || true)
    if [[ $current_uid == "$namespace_uid" && $owner == 'true' ]]; then
      kubectl delete namespace "$namespace" --wait=true --timeout=180s >/dev/null 2>&1 || { echo "Namespace cleanup failed: $namespace" >&2; result=1; }
      if [[ -n $pv && $pv_namespace == "$namespace" ]] && kubectl get pv "$pv" -o name >/dev/null 2>&1; then
        kubectl wait --for=delete "pv/$pv" --timeout=120s >/dev/null 2>&1 || { echo "Disposable PVC volume cleanup incomplete: $pv" >&2; result=1; }
      fi
    elif [[ -n $current_uid ]]; then
      echo "Probe namespace identity changed; not deleted: $namespace" >&2; result=1
    fi
  fi
  if [[ $work == /tmp/platform-auth-job.* && -d $work && ! -L $work ]]; then rm -rf -- "$work"; fi
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
[[ -z $(kubectl get namespace "$namespace" --ignore-not-found -o name) ]] || exit 1
namespace_uid=$(printf '{"apiVersion":"v1","kind":"Namespace","metadata":{"name":"%s","labels":{"hehmde.dev/disposable-test":"true"}}}' "$namespace" | kubectl create -f - -o jsonpath='{.metadata.uid}')
[[ $namespace_uid =~ ^[0-9a-f-]{36}$ ]] || { echo "Cannot verify namespace: $namespace" >&2; exit 1; }
export PROBE_NAMESPACE="$namespace" PROBE_SUFFIX="$suffix" PROBE_WORK="$work"
python3 <<'PY'
import base64,json,os,pathlib,secrets,subprocess,yaml
ns=os.environ['PROBE_NAMESPACE']; suffix=os.environ['PROBE_SUFFIX']; work=pathlib.Path(os.environ['PROBE_WORK'])
objects=[o for o in yaml.safe_load_all(base64.b64decode(os.environ['PROBE_RENDER_B64'])) if o]
allowed={
 ('ServiceAccount','platform-authentik-bootstrap'), ('Role','platform-authentik-bootstrap'),
 ('RoleBinding','platform-authentik-bootstrap'), ('ConfigMap','platform-authentik-blueprint'),
 ('ConfigMap','platform-authentik-bootstrap-code'), ('Job','platform-authentik-bootstrap-1'), ('Job','platform-authentik-database-1'),
 *{('Deployment',n) for n in ('postgres','platform-authentik-server','platform-authentik-worker')},
 *{('Service',n) for n in ('postgres','platform-authentik')},
 *{('NetworkPolicy',n) for n in ('postgres-clients','platform-authentik-server','platform-authentik-worker','platform-authentik-bootstrap')},
 *{(kind,n) for kind in ('ValidatingAdmissionPolicy','ValidatingAdmissionPolicyBinding') for n in
   ('platform-authentik-bootstrap-restrict','platform-authentik-bootstrap-identity','platform-authentik-bootstrap-connect',
    'platform-authentik-bootstrap-rbac','platform-protect-bootstrap')},
}
actual=[(o['kind'],o['metadata']['name']) for o in objects]
if len(actual)!=len(allowed) or set(actual)!=allowed:
    raise SystemExit('Probe render does not match the strict resource allowlist')
for o in objects:
    if o['kind'] not in ('ValidatingAdmissionPolicy','ValidatingAdmissionPolicyBinding') and o['metadata'].get('namespace')!='platform':
        raise SystemExit('Probe resource has an unexpected namespace')
policy_names={o['metadata']['name']:'probe-'+suffix+'-'+str(i) for i,o in enumerate(objects) if o['kind']=='ValidatingAdmissionPolicy'}
policies=[]; bindings=[]; resources=[]
def rewrite(value):
    if isinstance(value,dict): return {k:rewrite(v) for k,v in value.items()}
    if isinstance(value,list): return [rewrite(v) for v in value]
    if not isinstance(value,str): return value
    return (value.replace('system:serviceaccount:platform:', 'system:serviceaccount:'+ns+':')
                 .replace("request.namespace == 'platform'", "request.namespace == '"+ns+"'")
                 .replace("meta.helm.sh/release-namespace'] == 'platform'", "meta.helm.sh/release-namespace'] == '"+ns+"'"))
for obj in objects:
    kind=obj['kind']; meta=obj['metadata']; original=meta['name']
    if kind in ('PersistentVolume','PersistentVolumeClaim'): continue
    if kind in ('ValidatingAdmissionPolicy','ValidatingAdmissionPolicyBinding'):
        obj=rewrite(obj); obj['metadata']['name']=policy_names[original]; obj['metadata'].setdefault('annotations',{})['hehmde.dev/probe-namespace']=ns
        if kind=='ValidatingAdmissionPolicy':
            if original=='platform-protect-bootstrap':
                cond=obj['spec']['matchConditions'][0]
                cond['expression']="request.namespace == '"+ns+"' && ("+cond['expression']+")"
            policies.append(obj)
        else:
            obj['spec']['policyName']=policy_names[obj['spec']['policyName']]
            bindings.append(obj)
        continue
    if meta.get('namespace')=='platform': meta['namespace']=ns
    if kind=='RoleBinding':
        for subject in obj['subjects']:
            if subject.get('namespace')=='platform': subject['namespace']=ns
    if kind=='ConfigMap' and original=='platform-authentik-bootstrap-code':
        code=obj['data']['bootstrap.py']
        obj['data']['bootstrap.py']=(code.replace("NAMESPACE != 'platform'", "NAMESPACE != '"+ns+"'")
                                        .replace('/namespaces/platform/', '/namespaces/'+ns+'/')
                                        .replace("'namespace': 'platform'", "'namespace': '"+ns+"'")
                                        .replace("== 'platform'", "== '"+ns+"'")
                                        .replace("'meta.helm.sh/release-namespace': 'platform'", "'meta.helm.sh/release-namespace': '"+ns+"'")
                                        .replace("'platform-authentik-bootstrap-restrict'", repr(policy_names['platform-authentik-bootstrap-restrict']))
                                        .replace("'platform-protect-bootstrap'", repr(policy_names['platform-protect-bootstrap'])))
    resources.append(obj)
resources.insert(0,{'apiVersion':'v1','kind':'Secret','metadata':{'name':'platform-postgres-admin','namespace':ns},'stringData':{'POSTGRES_PASSWORD':secrets.token_hex(32)}})
resources.insert(0,{'apiVersion':'v1','kind':'PersistentVolumeClaim','metadata':{'name':'platform-postgres-data','namespace':ns},'spec':{'accessModes':['ReadWriteOnce'],'storageClassName':'local-path','resources':{'requests':{'storage':'1Gi'}}}})
resources.insert(0,{'apiVersion':'networking.k8s.io/v1','kind':'NetworkPolicy','metadata':{'name':'probe-ingress','namespace':ns},'spec':{'podSelector':{},'policyTypes':['Ingress'],'ingress':[{'from':[{'podSelector':{}}]}]}})
(work/'resources.yaml').write_text(yaml.safe_dump_all(resources,sort_keys=False))
# Apply individually and record exact UIDs immediately; bindings are removed first.
record=[]
for obj in policies+bindings:
    proc=subprocess.run(['kubectl','create','-f','-','-o','json'],input=json.dumps(obj),capture_output=True,text=True,check=True)
    actual=json.loads(proc.stdout); record.insert(0,(actual['kind'].lower(),actual['metadata']['name'],actual['metadata']['uid']))
    (work/'objects').write_text(''.join(' '.join(row)+'\n' for row in record))
PY
wait_for_job() {
  local state attempt
  for ((attempt=0; attempt<144; attempt++)); do
    state=$(kubectl -n "$namespace" get job platform-authentik-bootstrap-1 -o jsonpath='{range .status.conditions[*]}{.type}={.status}{" "}{end}') || return 1
    [[ $state != *'Failed=True'* && $state != *'FailureTarget=True'* ]] || return 1
    [[ $state != *'Complete=True'* ]] || return 0
    sleep 5
  done
  return 1
}
kubectl apply -f "$work/resources.yaml" >/dev/null
if ! wait_for_job; then
  kubectl -n "$namespace" get pods,jobs -o wide >&2 || true
  # Allow a direct, explicitly authorized inspection before guarded cleanup.
  sleep 90
  exit 1
fi
for name in postgres platform-authentik-worker platform-authentik-server; do
  kubectl -n "$namespace" rollout status "deployment/$name" --timeout=8m
done
secret_uid=$(kubectl -n "$namespace" get secret platform-authentik -o jsonpath='{.metadata.uid}')
subject_uid=$(kubectl -n "$namespace" get configmap platform-bootstrap -o jsonpath='{.metadata.uid}')
[[ $secret_uid =~ ^[0-9a-f-]{36}$ && $subject_uid =~ ^[0-9a-f-]{36}$ ]] || exit 1
probe='import sys; from authentik.core.models import User; u=User.objects.get(username="akadmin"); print("JOB_PROBE_OK" if u.check_password(sys.stdin.read()) else "JOB_PROBE_FAILED")'
output=$(kubectl -n "$namespace" get secret platform-authentik -o jsonpath='{.data.bootstrap-admin-password}' | base64 -d | kubectl -n "$namespace" exec -i deployment/platform-authentik-worker -c authentik -- ak shell -c "$probe" 2>"$work/probe-error")
[[ $output == *JOB_PROBE_OK* ]] || { echo 'Generated bootstrap password failed verification.' >&2; exit 1; }
kubectl -n "$namespace" delete job platform-authentik-bootstrap-1 --wait=true --timeout=90s >/dev/null
kubectl apply -f "$work/resources.yaml" >/dev/null
wait_for_job || { echo 'Bootstrap Job did not complete on rerun.' >&2; exit 1; }
[[ $(kubectl -n "$namespace" get secret platform-authentik -o jsonpath='{.metadata.uid}') == "$secret_uid" ]] || exit 1
[[ $(kubectl -n "$namespace" get configmap platform-bootstrap -o jsonpath='{.metadata.uid}') == "$subject_uid" ]] || exit 1
kubectl -n "$namespace" delete job platform-authentik-bootstrap-1 --wait=true --timeout=90s >/dev/null
kubectl -n "$namespace" delete secret platform-authentik >/dev/null
kubectl apply -f "$work/resources.yaml" >/dev/null
kubectl -n "$namespace" wait --for=condition=failed job/platform-authentik-bootstrap-1 --timeout=180s >/dev/null
[[ -z $(kubectl -n "$namespace" get secret platform-authentik --ignore-not-found -o name) ]] || { echo 'Test Secret unexpectedly recreated.' >&2; exit 1; }
echo 'Disposable rendered authentik bootstrap Job, idempotence and missing-Secret failure observed.'
