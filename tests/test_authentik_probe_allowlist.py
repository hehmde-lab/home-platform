"""Ensure the disposable probe rejects any unrelated resource before applying it."""
import base64
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class ProbeAllowlistTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (ROOT / 'tests/manual/authentik-job-probe.sh').read_text()
        cls.validation = source[source.index('objects=[o for o in yaml.safe_load_all'):source.index('policy_names={')]
        rendered = subprocess.check_output([
            'helm', 'template', 'home-platform', 'helm/home-platform', '--namespace', 'platform',
            '--set', 'identity.authentik.enabled=true', '--set', 'identity.authentik.bootstrap.automated=true',
            '--set', 'identity.authentik.bootstrap.apiEndpoints[0].address=10.43.0.1',
            '--set', 'identity.authentik.bootstrap.apiEndpoints[0].port=443',
            '--set', 'identity.authentik.baseUrl=https://integration.invalid'], cwd=ROOT)
        cls.objects = [o for o in yaml.safe_load_all(rendered) if o]

    def validate(self, objects):
        encoded = base64.b64encode(yaml.safe_dump_all(objects).encode()).decode()
        fake_os = SimpleNamespace(environ={'PROBE_RENDER_B64': encoded})
        exec(self.validation, {'base64': base64, 'yaml': yaml, 'os': fake_os})

    def test_full_chart_fails_closed(self):
        with self.assertRaisesRegex(SystemExit, 'strict resource allowlist'):
            self.validate(self.objects)

    def test_wrong_namespace_fails_closed(self):
        filtered = [o for o in self.objects if o['kind'] not in ('StorageClass', 'PersistentVolume', 'PersistentVolumeClaim')
                    and (o['metadata']['name'].startswith('platform-authentik') or o['metadata']['name'] in ('platform-protect-bootstrap', 'postgres', 'postgres-clients'))]
        self.validate(filtered)
        selected = next(o for o in filtered if o['kind'] == 'ServiceAccount')
        selected['metadata']['namespace'] = 'default'
        with self.assertRaisesRegex(SystemExit, 'unexpected namespace'):
            self.validate(filtered)


if __name__ == '__main__':
    unittest.main()
