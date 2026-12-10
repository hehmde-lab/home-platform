#!/usr/bin/env bash
# Required variable: TAILSCALE_API_TOKEN (prompted securely at runtime).
# Run as root from a checkout on the initialized Debian server.
set -Eeuo pipefail
umask 077

[[ $EUID -eq 0 ]] || { echo 'Run as root (sudo bash scripts/setup-home-platform.sh).' >&2; exit 1; }
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
. "$SCRIPT_DIR/k3s-encryption-check.sh"
CHART_DIR=$(cd -- "$SCRIPT_DIR/../helm/home-platform" && pwd)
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

tailscale_bootstrap() {
python3 - <<'PY'
import getpass, json, re, subprocess, sys, urllib.error, urllib.request

TAILSCALE_API_TOKEN = getpass.getpass('Tailscale bootstrap API token (input hidden): ')
token = TAILSCALE_API_TOKEN
if not token:
    sys.exit('Tailscale bootstrap token is required')
base = 'https://api.tailscale.com/api/v2/tailnet/-/'
def api(method, path, data=None, headers=None):
    h = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json'}
    if headers: h.update(headers)
    if isinstance(data, (dict, list)):
        data = json.dumps(data).encode()
        h['Content-Type'] = 'application/json'
    elif isinstance(data, str): data = data.encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, data=data, headers=h, method=method), timeout=30) as response:
            return response.read(), response.headers
    except urllib.error.HTTPError as error:
        raise RuntimeError('Tailscale API ' + method + ' ' + path + ' failed with HTTP ' + str(error.code)) from None
    except urllib.error.URLError:
        raise RuntimeError('Tailscale API request failed; check network connectivity') from None

# Tokenize structural HuJSON syntax while leaving whitespace and comments untouched.
def tokens(s):
    rx = re.compile(r'\s+|//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|[{}\[\]:,]|[^\s{}\[\]:,]+')
    out = []
    for m in rx.finditer(s):
        t = m.group()
        if t.isspace() or t.startswith('//') or t.startswith('/*'): continue
        out.append((t, m.start(), m.end()))
    return out

def object_members(ts, start):
    if ts[start][0] != '{': raise ValueError('expected object')
    members = {}
    i = start + 1
    while i < len(ts) and ts[i][0] != '}':
        key = json.loads(ts[i][0]); i += 1
        if ts[i][0] != ':': raise ValueError('expected colon')
        i += 1
        begin = i
        if ts[i][0] in ('{', '['):
            depth = 0
            while i < len(ts):
                if ts[i][0] in ('{', '['): depth += 1
                elif ts[i][0] in ('}', ']'):
                    depth -= 1
                    if not depth:
                        i += 1
                        break
                i += 1
            if depth: raise ValueError('unclosed structure')
        else: i += 1
        if key in members: raise ValueError('duplicate policy key')
        members[key] = (begin, i)
        if ts[i][0] == ',': i += 1
        elif ts[i][0] != '}': raise ValueError('expected comma')
    if i == len(ts): raise ValueError('unclosed object')
    return members, i

try:
    # Use the human-readable source for writes, and the normalized API view for checks.
    raw, hdr = api('GET', 'acl', headers={'Accept': 'application/hujson'})
    etag = hdr.get('ETag')
    if not etag: raise RuntimeError('Policy ETag missing; refusing unsafe policy update')
    normalized, hdr2 = api('GET', 'acl', headers={'Accept': 'application/json'})
    if hdr2.get('ETag') != etag: raise RuntimeError('Policy changed while reading; retry')
    policy = json.loads(normalized)
    tagowners = policy.get('tagOwners', policy.get('tagowners', {}))
    if not isinstance(tagowners, dict): raise RuntimeError('Policy tagOwners must be an object')
    required = {'tag:k8s-operator': [], 'tag:k8s': ['tag:k8s-operator'], 'tag:gugum': ['tag:k8s-operator']}
    missing = {}
    for tag, owners in required.items():
        if tag not in tagowners: missing[tag] = owners
        elif not isinstance(tagowners[tag], list) or any(o not in tagowners[tag] for o in owners):
            raise RuntimeError('Existing tag ownership conflicts with setup; review ' + tag)
    if missing:
        source = raw.decode('utf-8'); ts = tokens(source)
        root, root_close = object_members(ts, 0)
        prop = 'tagOwners' if 'tagOwners' in root else 'tagowners' if 'tagowners' in root else None
        if prop:
            members, close = object_members(ts, root[prop][0])
            insertion = ', '.join(json.dumps(k) + ': ' + json.dumps(v) for k,v in missing.items())
        else:
            members, close = root, root_close
            insertion = '"tagOwners": ' + json.dumps(required)
        prefix = ', ' if members and ts[close - 1][0] != ',' else ''
        source = source[:ts[close][1]] + '\n' + prefix + insertion + '\n' + source[ts[close][1]:]
        api('POST', 'acl', source, {'Content-Type': 'application/hujson', 'If-Match': etag})
    print('HTTPS certificates publish machine and tailnet DNS names in certificate transparency logs.')
    api('POST', 'dns/preferences', {'magicDNS': True})
    api('PATCH', 'settings', {'httpsEnabled': True})
    print('Existing access grants are preserved; review them before exposing Gugum.')
    existing = subprocess.run(['kubectl', '-n', 'tailscale', 'get', 'secret', 'operator-oauth', '-o', 'name', '--ignore-not-found'], capture_output=True, text=True)
    if existing.returncode:
        raise RuntimeError('Unable to inspect existing operator OAuth Secret')
    if existing.stdout.strip():
        print('Using existing operator OAuth Secret.')
    else:
        response, _ = api('POST', 'keys', {'keyType': 'client', 'description': 'home-platform-operator', 'tags': ['tag:k8s-operator'], 'scopes': ['services', 'devices:core', 'auth_keys']})
        created = json.loads(response)
        client_id, client_secret = created['id'], created['key']
        secret = {'apiVersion':'v1', 'kind':'Secret', 'metadata':{'name':'operator-oauth','namespace':'tailscale'}, 'type':'Opaque', 'stringData':{'client_id':client_id,'client_secret':client_secret}}
        result = subprocess.run(['kubectl', 'create', '-f', '-'], input=json.dumps(secret), text=True, stdout=subprocess.DEVNULL)
        if result.returncode:
            try: api('DELETE', 'keys/' + client_id)
            except Exception: print('Could not revoke failed operator OAuth client; revoke it in Tailscale.', file=sys.stderr)
            raise RuntimeError('Could not create operator OAuth Secret')
        print('Created operator OAuth Secret.')
except (RuntimeError, ValueError, KeyError, json.JSONDecodeError) as error:
    sys.exit(str(error))
PY
}

tailscale_bootstrap

helm upgrade --install home-platform "$CHART_DIR" --namespace platform \
  --set tailscaleOperator.enabled=true --wait --timeout 10m
verify_platform
echo 'Platform and Tailscale operator deployments rolled out; verify the operator node in the Tailscale console.'
echo "Back up $credentials securely outside this server; it contains administrator credentials."
