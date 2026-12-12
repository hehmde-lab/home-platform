"""Test source ConfigMap lifecycle using Helm and a fake Kubernetes API."""
import http.server
import pathlib
import subprocess
import tempfile
import threading
import unittest
import yaml
from test_platform_bootstrap import FakeApi, ROOT

UID = 'a' * 64

class AdministratorChartTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.HTTPServer(('127.0.0.1', 0), FakeApi)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.temp = tempfile.TemporaryDirectory()
        cls.kube = pathlib.Path(cls.temp.name) / 'config'
        cls.kube.write_text(f'''apiVersion: v1
kind: Config
clusters:
- name: local
  cluster: {{server: "http://127.0.0.1:{cls.server.server_port}"}}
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
    def setUp(self):
        FakeApi.binding_enabled = True
        FakeApi.bootstrap = None
    def render(self, uid=UID):
        return subprocess.run(['helm','template','home-platform',str(ROOT / 'helm/home-platform'),
                               '--namespace','platform','--set-string','platformBootstrap.administratorSubject='+uid,
                               '-s','templates/platform-bootstrap-configmap.yaml','--dry-run=server',
                               '--disable-openapi-validation','--kubeconfig',str(self.kube)],
                              capture_output=True,text=True)
    def managed(self, uid=UID):
        return {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'platform-bootstrap','namespace':'platform',
                'labels':{'app.kubernetes.io/managed-by':'Helm'},
                'annotations':{'meta.helm.sh/release-name':'home-platform','meta.helm.sh/release-namespace':'platform'}},
                'immutable':True,'data':{'administratorSubject':uid}}
    def test_missing_legacy_bootstrap_value_renders_without_identity(self):
        result = subprocess.run(['helm', 'template', 'home-platform', str(ROOT / 'helm/home-platform'),
                                 '--namespace', 'platform', '--set-json', 'platformBootstrap=null'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        resources = [item for item in yaml.safe_load_all(result.stdout) if item]
        self.assertFalse(any(item['kind'] == 'ConfigMap' and item['metadata']['name'] == 'platform-bootstrap'
                             for item in resources))

    def test_initial_identity_is_immutable_and_retained(self):
        result=self.render()
        self.assertEqual(result.returncode,0,result.stderr)
        config=yaml.safe_load(result.stdout)
        self.assertTrue(config['immutable'])
        self.assertEqual(config['data']['administratorSubject'],UID)
        self.assertEqual(config['metadata']['annotations']['helm.sh/resource-policy'],'keep')
    def test_rerun_preserves_matching_owned_identity(self):
        FakeApi.bootstrap=self.managed()
        result=self.render()
        self.assertEqual(result.returncode,0,result.stderr)
    def test_policy_must_exist_before_identity_creation(self):
        FakeApi.binding_enabled = False
        result = self.render()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('install the platform bootstrap admission protection', result.stderr)

    def test_existing_identity_cannot_change_or_disappear(self):
        FakeApi.bootstrap=self.managed()
        for uid in ('b'*64,''):
            with self.subTest(uid=uid):
                result=self.render(uid)
                self.assertNotEqual(result.returncode,0)
                self.assertIn('cannot be',result.stderr)
    def test_existing_standalone_identity_is_not_adopted(self):
        FakeApi.bootstrap={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'platform-bootstrap','namespace':'platform'},
                           'immutable':True,'data':{'administratorSubject':UID}}
        result=self.render()
        self.assertNotEqual(result.returncode,0)
        self.assertIn('not owned',result.stderr)
    def test_rejects_invalid_or_mutable(self):
        self.assertNotEqual(self.render('not-uid').returncode,0)
        FakeApi.bootstrap=self.managed(); FakeApi.bootstrap['immutable']=False
        self.assertNotEqual(self.render().returncode,0)

if __name__ == '__main__':
    unittest.main()
