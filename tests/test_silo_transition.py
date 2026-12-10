"""Verify the storage boundary for the historical Silo transition chart."""
import subprocess
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def render(chart, *args):
    output = subprocess.run(
        ['helm', 'template', 'home-platform', str(ROOT / chart), '--namespace', 'platform', *args],
        check=True, capture_output=True, text=True,
    ).stdout
    return [doc for doc in yaml.safe_load_all(output) if isinstance(doc, dict)]


class SiloTransitionTests(unittest.TestCase):
    def test_transition_selects_retained_silo_volume(self):
        docs = render('helm/silo-transition', '-f', str(ROOT / 'helm/silo-transition/silo-rename-values.yaml'))
        pvs = {d['metadata']['name']: d for d in docs if d['kind'] == 'PersistentVolume'}
        self.assertEqual(pvs['platform-silo-data']['spec']['local']['path'], '/var/lib/platform/silo')
        self.assertEqual(pvs['platform-silo-data']['spec']['persistentVolumeReclaimPolicy'], 'Retain')
        deployment = next(d for d in docs if d['kind'] == 'Deployment' and d['metadata']['name'] == 'silo')
        pod = deployment['spec']['template']['spec']
        self.assertEqual(pod['volumes'][0]['persistentVolumeClaim']['claimName'], 'platform-silo-data')
        self.assertIn('@sha256:03a0c8c46c8d171499b7a7765aaea4e868b1efa6c2706b792f863ceffcf3a293', pod['containers'][0]['image'])
        self.assertEqual(deployment['spec']['strategy']['type'], 'Recreate')
        service = next(d for d in docs if d['kind'] == 'Service' and d['metadata']['name'] == 'silo')
        self.assertEqual(service['spec']['selector']['app.kubernetes.io/name'], 'silo')
        config = next(d for d in docs if d['kind'] == 'ConfigMap' and d['metadata']['name'] == 'gugum-platform-contract')
        self.assertEqual(config['data']['GUGUM_MEDIA_S3_ENDPOINT'], 'http://silo.platform.svc.cluster.local:9000')

    def test_fresh_platform_chart_uses_distinct_silo_volume(self):
        docs = render('helm/home-platform')
        deployment = next(d for d in docs if d['kind'] == 'Deployment' and d['metadata']['name'] == 'silo')
        pod = deployment['spec']['template']['spec']
        self.assertEqual(pod['volumes'][0]['persistentVolumeClaim']['claimName'], 'platform-silo-data')
        self.assertTrue(pod['containers'][0]['image'].startswith('docker.io/pgsty/silo@sha256:'))


if __name__ == '__main__':
    unittest.main()
