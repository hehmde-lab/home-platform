"""One-time authentik credentials and platform administrator bootstrap.

Runs only as the restricted platform bootstrap service account. Never writes secrets
into Helm values or logs; refuses to generate replacements over retained data.
"""
import base64
import hashlib
import json
import os
import re
import secrets
import ssl
import subprocess
import time
import urllib.error
import urllib.request

NAMESPACE = os.environ.get('POD_NAMESPACE', '')
if NAMESPACE != 'platform':
    raise SystemExit('Bootstrap requires the platform namespace')
HOST = os.environ['KUBERNETES_SERVICE_HOST']
if ':' in HOST:
    HOST = '[' + HOST + ']'
API = 'https://' + HOST + ':' + os.environ.get('KUBERNETES_SERVICE_PORT_HTTPS', '443')
SERVICE = '/var/run/secrets/kubernetes.io/serviceaccount'

def request(method, path, payload=None):
    token = open(SERVICE + '/token', encoding='utf-8').read().strip()
    context = ssl.create_default_context(cafile=SERVICE + '/ca.crt')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        with opener.open(req, timeout=10) as response:
            raw = response.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise RuntimeError('Kubernetes response too large')
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if code == 404 and method == 'GET':
            return None
        if code == 409 and method == 'POST':
            return None
        raise RuntimeError('Kubernetes request failed') from None

def require_guard(path, payload, policy, message):
    """A dry-run must be denied before this service account writes any data."""
    token = open(SERVICE + '/token', encoding='utf-8').read().strip()
    context = ssl.create_default_context(cafile=SERVICE + '/ca.crt')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
    req = urllib.request.Request(API + path + '?dryRun=All', data=json.dumps(payload).encode(), method='POST',
                                 headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        with opener.open(req, timeout=10):
            raise RuntimeError('Bootstrap admission guard is not enforcing restrictions')
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            status = json.load(exc)
        except (ValueError, OSError):
            status = {}
        exc.close()
        if not isinstance(status, dict):
            status = {}
        expected = f"ValidatingAdmissionPolicy '{policy}'"
        detail = status.get('message', '')
        if code != 422 or status.get('reason') != 'Invalid' or expected not in detail or message not in detail:
            raise RuntimeError(f'Cannot verify bootstrap admission guard (HTTP {code})') from None

def verify_guards():
    require_guard('/api/v1/namespaces/platform/secrets',
                  {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'bootstrap-denied-probe', 'namespace': 'platform'}},
                  'platform-authentik-bootstrap-restrict', 'Authentik bootstrap may create only its named Secret and platform identity')
    require_guard('/api/v1/namespaces/platform/configmaps',
                  {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': 'platform-bootstrap', 'namespace': 'platform'},
                   'immutable': True, 'data': {'administratorSubject': 'invalid'}},
                  'platform-protect-bootstrap', 'Only platform administrators may change platform bootstrap identity')

SECRET_PATH = '/api/v1/namespaces/platform/secrets/platform-authentik'
CONFIG_PATH = '/api/v1/namespaces/platform/configmaps/platform-bootstrap'
RECONCILER_PATH = '/api/v1/namespaces/platform/secrets/platform-authentik-reconciler'
RECONCILER_MARK = 'home-platform-reconciler-v1'

def decode(secret, key):
    try:
        value = base64.b64decode(secret['data'][key], validate=True).decode()
        if not value:
            raise ValueError()
        return value
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise RuntimeError('Existing authentik Secret is incomplete') from None

def generate_secret(data_path):
    password = secrets.token_urlsafe(32)
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 1000000)
    password_hash = 'pbkdf2_sha256$1000000$' + salt + '$' + base64.b64encode(digest).decode()
    values = {'postgres-password': secrets.token_hex(32), 'secret-key': secrets.token_hex(32),
              'bootstrap-password-hash': password_hash, 'bootstrap-admin-password': password}
    payload = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'platform-authentik', 'namespace': 'platform'},
               'type': 'Opaque', 'data': {key: base64.b64encode(value.encode()).decode() for key, value in values.items()}}
    return request('POST', '/api/v1/namespaces/platform/secrets', payload) or request('GET', SECRET_PATH)

def credentials(data_path):
    secret = request('GET', SECRET_PATH)
    if secret is None:
        if request('GET', CONFIG_PATH) is not None:
            raise RuntimeError('Existing platform identity has no authentik Secret; restore credentials')
        secret = generate_secret(data_path)
    if not secret:
        raise RuntimeError('Unable to create or read authentik Secret')
    decode(secret, 'bootstrap-password-hash')
    return decode(secret, 'postgres-password'), decode(secret, 'secret-key')

def authentik_uid(db_password, secret_key, existing_uid=None):
    env = os.environ.copy()
    env.update({'AUTHENTIK_POSTGRESQL__HOST': 'postgres',
                'AUTHENTIK_POSTGRESQL__NAME': 'authentik', 'AUTHENTIK_POSTGRESQL__USER': 'authentik',
                'AUTHENTIK_POSTGRESQL__PASSWORD': db_password, 'AUTHENTIK_SECRET_KEY': secret_key})
    if existing_uid is not None:
        if not re.fullmatch('[0-9a-f]{64}', existing_uid):
            raise RuntimeError('Existing platform administrator identity is invalid')
        # UID is stable across a username change. Do not discover a replacement
        # administrator or silently accept a missing/disabled identity.
        query = ('from authentik.core.models import User; '
                 f'print("\\n".join(u.uid for u in User.objects.filter(is_active=True) if u.uid == "{existing_uid}"))')
    else:
        query = 'from authentik.core.models import User; print(User.objects.get(username="akadmin").uid)'
    for _ in range(120):
        try:
            result = subprocess.run(['ak', 'shell', '-c', query], env=env, capture_output=True, text=True, timeout=20)
            lines = [line.strip() for line in result.stdout.splitlines() if re.fullmatch('[0-9a-f]{64}', line.strip())]
            if result.returncode == 0 and len(lines) == 1:
                return lines[0]
        except subprocess.TimeoutExpired:
            pass
        time.sleep(5)
    raise RuntimeError('Authentik administrator did not become available')

def ensure_initial_outpost_host(db_password, secret_key, origin):
    if not re.fullmatch(r'https://[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?', origin) or '..' in origin:
        raise RuntimeError('Authentik origin is invalid')
    env = os.environ.copy()
    env.update({'AUTHENTIK_POSTGRESQL__HOST': 'postgres',
                'AUTHENTIK_POSTGRESQL__NAME': 'authentik', 'AUTHENTIK_POSTGRESQL__USER': 'authentik',
                'AUTHENTIK_POSTGRESQL__PASSWORD': db_password, 'AUTHENTIK_SECRET_KEY': secret_key,
                'PLATFORM_BOOTSTRAP_ORIGIN': origin})
    # Preserve every existing outpost setting and refuse a conflicting host.
    query = '''import os, sys
from authentik.outposts.models import Outpost
o = Outpost.objects.get(name="authentik Embedded Outpost")
c = o.config
expected = os.environ["PLATFORM_BOOTSTRAP_ORIGIN"]
if c.authentik_host not in ("", expected):
    sys.exit(42)
if not c.authentik_host:
    c.authentik_host = expected
    o.config = c
    o.save(update_fields=["_config"])
print("PLATFORM_OUTPOST_HOST_READY")
'''
    for _ in range(120):
        try:
            result = subprocess.run(['ak', 'shell', '-c', query], env=env, capture_output=True, text=True, timeout=20)
            if result.returncode == 42:
                raise RuntimeError('Existing embedded outpost host differs; review the identity configuration')
            if result.returncode == 0 and 'PLATFORM_OUTPOST_HOST_READY' in result.stdout.splitlines():
                return
        except subprocess.TimeoutExpired:
            pass
        time.sleep(5)
    raise RuntimeError('Authentik embedded outpost did not become available')

def subject_matches(current, uid, release):
    metadata = current.get('metadata', {})
    labels = metadata.get('labels', {})
    annotations = metadata.get('annotations', {})
    return (current.get('immutable') is True and current.get('data', {}).get('administratorSubject') == uid
            and labels.get('app.kubernetes.io/managed-by') == 'Helm'
            and annotations.get('meta.helm.sh/release-name') == release
            and annotations.get('meta.helm.sh/release-namespace') == 'platform')

def configure_subject(uid, release):
    current = request('GET', CONFIG_PATH)
    if current is not None:
        if not subject_matches(current, uid, release):
            raise RuntimeError('Existing platform administrator configuration differs; use recovery procedure')
        return
    payload = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': 'platform-bootstrap', 'namespace': 'platform',
               'labels': {'app.kubernetes.io/managed-by': 'Helm'}, 'annotations': {
                   'meta.helm.sh/release-name': release, 'meta.helm.sh/release-namespace': 'platform',
                   'helm.sh/resource-policy': 'keep'}}, 'immutable': True,
               'data': {'administratorSubject': uid}}
    created = request('POST', '/api/v1/namespaces/platform/configmaps', payload)
    if created is None:
        current = request('GET', CONFIG_PATH)
        if not current or not subject_matches(current, uid, release):
            raise RuntimeError('Concurrent administrator identity differs; use recovery procedure')

def reconciler_secret_token(secret):
    if (secret.get('type') != 'Opaque' or set(secret.get('data', {})) != {'token'}
            or secret.get('metadata', {}).get('labels', {}).get('home-platform.hehmde.dev/managed') != RECONCILER_MARK):
        raise RuntimeError('Existing reconciler Secret is not managed; use recovery procedure')
    return decode(secret, 'token')

def ensure_reconciler(db_password, secret_key):
    existing = request('GET', RECONCILER_PATH)
    current = reconciler_secret_token(existing) if existing is not None else None
    env = os.environ.copy()
    env.update({'AUTHENTIK_POSTGRESQL__HOST': 'postgres', 'AUTHENTIK_POSTGRESQL__NAME': 'authentik',
                'AUTHENTIK_POSTGRESQL__USER': 'authentik', 'AUTHENTIK_POSTGRESQL__PASSWORD': db_password,
                'AUTHENTIK_SECRET_KEY': secret_key})
    try:
        result = subprocess.run(['ak', 'shell', '-c', "exec(open('/bootstrap/reconciler.py').read())"],
                                env=env, input=json.dumps({'token': current}), capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError('Reconciler identity bootstrap failed; inspect the recovery procedure') from None
    lines = [line[len('RECONCILER_TOKEN:'):] for line in result.stdout.splitlines() if line.startswith('RECONCILER_TOKEN:')]
    if result.returncode != 0 or len(lines) != 1 or not re.fullmatch(r'[A-Za-z0-9_-]{32,4096}', lines[0]):
        raise RuntimeError('Reconciler identity bootstrap failed; inspect the recovery procedure')
    token = lines[0]
    if current is not None:
        if not secrets.compare_digest(current, token):
            raise RuntimeError('Reconciler token and Secret differ; use recovery procedure')
        return
    payload = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'platform-authentik-reconciler',
               'namespace': 'platform', 'labels': {'home-platform.hehmde.dev/managed': RECONCILER_MARK}},
               'type': 'Opaque', 'data': {'token': base64.b64encode(token.encode()).decode()}}
    created = request('POST', '/api/v1/namespaces/platform/secrets', payload)
    if created is None:
        created = request('GET', RECONCILER_PATH)
    if not created or not secrets.compare_digest(reconciler_secret_token(created), token):
        raise RuntimeError('Concurrent reconciler Secret differs; use recovery procedure')

def main():
    verify_guards()
    db_password, secret_key = credentials(None)
    release = os.environ['HELM_RELEASE']
    current = request('GET', CONFIG_PATH)
    existing_uid = None
    if current is not None:
        existing_uid = current.get('data', {}).get('administratorSubject', '')
        if not re.fullmatch('[0-9a-f]{64}', existing_uid) or not subject_matches(current, existing_uid, release):
            raise RuntimeError('Existing platform administrator configuration differs; use recovery procedure')
    uid = authentik_uid(db_password, secret_key, existing_uid)
    if existing_uid is not None and uid != existing_uid:
        raise RuntimeError('Existing platform administrator identity differs; use recovery procedure')
    if existing_uid is None:
        ensure_initial_outpost_host(db_password, secret_key, os.environ.get('AUTHENTIK_WEB__BASE_URL', ''))
    configure_subject(uid, release)
    ensure_reconciler(db_password, secret_key)
    print('Authentik administrator bootstrap complete')

if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('Authentik bootstrap failed: ' + str(error), file=__import__('sys').stderr)
        raise SystemExit(1)
