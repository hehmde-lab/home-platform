"""Exercise platform identity lookup without a real Kubernetes cluster."""
import http.server
import json
import pathlib
import subprocess
import tempfile
import threading
import unittest
import urllib.parse
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]

class FakeApi(http.server.BaseHTTPRequestHandler):
    bootstrap = {'immutable': True, 'data': {'administratorSubject': 'a' * 64}}
    binding_enabled = True
    def log_message(self, *args):
        pass
    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        def resource(name, kind):
            return {'name': name, 'singularName': '', 'namespaced': True, 'kind': kind, 'verbs': ['get', 'list']}
        resources = [resource('configmaps', 'ConfigMap'), resource('serviceaccounts', 'ServiceAccount'), resource('services', 'Service'), resource('persistentvolumeclaims', 'PersistentVolumeClaim'), dict(resource('persistentvolumes', 'PersistentVolume'), namespaced=False)]
        groups = ['apps', 'batch', 'rbac.authorization.k8s.io', 'networking.k8s.io', 'admissionregistration.k8s.io', 'storage.k8s.io']
        kinds = {'apps': [resource('deployments', 'Deployment')], 'batch': [resource('jobs', 'Job')],
                 'rbac.authorization.k8s.io': [resource('roles', 'Role'), resource('rolebindings', 'RoleBinding')],
                 'networking.k8s.io': [resource('networkpolicies', 'NetworkPolicy')],
                 'storage.k8s.io': [dict(resource('storageclasses', 'StorageClass'), namespaced=False)],
                 'admissionregistration.k8s.io': [dict(resource('validatingadmissionpolicies', 'ValidatingAdmissionPolicy'), namespaced=False), dict(resource('validatingadmissionpolicybindings', 'ValidatingAdmissionPolicyBinding'), namespaced=False)]}
        docs = {'/version': {'major': '1', 'minor': '36', 'gitVersion': 'v1.36.1'},
                '/api': {'kind': 'APIVersions', 'versions': ['v1']},
                '/apis': {'kind': 'APIGroupList', 'apiVersion': 'v1', 'groups': [{'name': g, 'versions': [{'groupVersion': g + '/v1', 'version': 'v1'}], 'preferredVersion': {'groupVersion': g + '/v1', 'version': 'v1'}} for g in groups]},
                '/api/v1': {'kind': 'APIResourceList', 'apiVersion': 'v1', 'groupVersion': 'v1', 'resources': resources},
                '/api/v1/namespaces/platform/configmaps/platform-bootstrap': self.bootstrap}
        docs.update({f'/apis/{g}/v1': {'kind': 'APIResourceList', 'apiVersion': 'v1', 'groupVersion': g + '/v1', 'resources': kinds[g]} for g in groups})
        docs['/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicies/platform-protect-bootstrap'] = {'apiVersion': 'admissionregistration.k8s.io/v1', 'kind': 'ValidatingAdmissionPolicy', 'metadata': {'name': 'platform-protect-bootstrap', 'labels': {'app.kubernetes.io/managed-by': 'Helm'}, 'annotations': {'meta.helm.sh/release-name': 'home-platform', 'meta.helm.sh/release-namespace': 'platform'}}, 'spec': {'failurePolicy': 'Fail'}}
        docs['/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicybindings/platform-protect-bootstrap'] = {'apiVersion': 'admissionregistration.k8s.io/v1', 'kind': 'ValidatingAdmissionPolicyBinding', 'metadata': {'name': 'platform-protect-bootstrap', 'labels': {'app.kubernetes.io/managed-by': 'Helm'}, 'annotations': {'meta.helm.sh/release-name': 'home-platform', 'meta.helm.sh/release-namespace': 'platform'}}, 'spec': {'policyName': 'platform-protect-bootstrap', 'validationActions': ['Deny']}}
        if not self.binding_enabled:
            docs.pop('/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicybindings/platform-protect-bootstrap', None)
        body = docs.get(path)
        self.send_response(200 if body else 404)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(body or {'kind': 'Status', 'code': 404}).encode())

class BootstrapChartTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.HTTPServer(('127.0.0.1', 0), FakeApi)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.temp = tempfile.TemporaryDirectory()
        cls.kube = pathlib.Path(cls.temp.name) / 'config'
        cls.kube.write_text(f'''apiVersion: v1
kind: Config
clusters:
- name: local
  cluster:
    server: http://127.0.0.1:{cls.server.server_port}
contexts:
- name: local
  context: {{cluster: local, user: local}}
current-context: local
users:
- name: local
  user: {{}}
''')
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.temp.cleanup()
    def render(self, *extra):
        return subprocess.run(['helm', 'template', 'app', str(ROOT / 'helm/application'), '--namespace', 'gugum',
                               '--set', 'platformBootstrap.enabled=true', '--dry-run=server',
                               '--disable-openapi-validation', '--kubeconfig', str(self.kube), *extra],
                              capture_output=True, text=True)
    def setUp(self):
        FakeApi.binding_enabled = True
        FakeApi.bootstrap = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': 'platform-bootstrap', 'namespace': 'platform'},
                             'immutable': True, 'data': {'administratorSubject': 'a' * 64}}
    def test_immutable_identity_copied_from_platform(self):
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stderr)
        objects = [o for o in yaml.safe_load_all(result.stdout) if o]
        cm = next(o for o in objects if o['kind'] == 'ConfigMap' and o['metadata']['name'] == 'platform-bootstrap')
        self.assertEqual(cm['metadata']['namespace'], 'gugum')
        self.assertTrue(cm['immutable'])
        self.assertEqual(cm['data']['administratorSubject'], 'a' * 64)
    def test_missing_mutable_or_invalid_source_fails_closed(self):
        for value in (None, {'immutable': False, 'data': {'administratorSubject': 'a'*64}},
                      {'immutable': True, 'data': {'administratorSubject': 'invalid'}}):
            with self.subTest(value=value):
                FakeApi.bootstrap = value
                self.assertNotEqual(self.render().returncode, 0)
    def test_missing_admission_binding_fails_closed(self):
        FakeApi.binding_enabled = False
        result = self.render()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('admission protection is unavailable', result.stderr)

    def test_own_configmap_and_alternate_platform_are_rejected(self):
        self.assertNotEqual(self.render('--set-string', 'configMaps.platform-bootstrap.administratorSubject=' + 'b'*64).returncode, 0)
        self.assertNotEqual(self.render('--set', 'platform.namespace=other').returncode, 0)
        self.assertNotEqual(self.render('--set-string', 'platformBootstrap.administratorSubject=' + 'b'*64).returncode, 0)

if __name__ == '__main__':
    unittest.main()
