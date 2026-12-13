import pathlib
import subprocess
import unittest

import yaml


CHART = pathlib.Path(__file__).resolve().parents[1] / 'helm' / 'home-platform'
ISOLATION = [
    '--set', 'authorization.tailscale.enabled=true',
    '--set', 'authorization.tailscale.httpsIngress=true',
    '--set', 'authorization.tailscale.isolationManaged=true',
]


class GatewayIsolationTest(unittest.TestCase):
    def render(self, *args):
        return subprocess.run(['helm', 'template', 'home-platform', str(CHART), '--namespace', 'platform', *args],
                              capture_output=True, text=True)

    def test_isolation_can_be_staged_before_gateway_and_is_retained(self):
        result = self.render(*ISOLATION)
        self.assertEqual(result.returncode, 0, result.stderr)
        resources = [x for x in yaml.safe_load_all(result.stdout) if x]
        find = lambda kind, name: next(x for x in resources if x['kind'] == kind and x['metadata']['name'] == name)
        traefik = find('HelmChartConfig', 'traefik')
        self.assertEqual(yaml.safe_load(traefik['spec']['valuesContent'])['service']['type'], 'ClusterIP')
        self.assertEqual(traefik['metadata']['namespace'], 'kube-system')
        proxy_class = find('ProxyClass', 'platform-gateway-isolated')
        self.assertEqual(find('ProxyGroup', 'platform-gateway')['spec']['proxyClass'], 'platform-gateway-isolated')
        labels = proxy_class['spec']['statefulSet']['pod']['labels']
        policy = find('NetworkPolicy', 'platform-traefik-gateway-only')
        peer = policy['spec']['ingress'][0]['from'][0]
        self.assertEqual(peer['podSelector']['matchLabels'], labels)
        self.assertEqual(peer['namespaceSelector']['matchLabels']['kubernetes.io/metadata.name'], 'tailscale')
        self.assertEqual(policy['spec']['ingress'][0]['ports'], [{'protocol': 'TCP', 'port': 'web'}])
        for item in (traefik, proxy_class, policy):
            self.assertEqual(item['metadata']['annotations']['helm.sh/resource-policy'], 'keep')
        self.assertFalse(any(x['kind'] == 'Ingress' and x['metadata']['name'] == 'platform-tailscale-gateway'
                             for x in resources))

    def test_isolation_requires_supported_https_topology(self):
        missing = self.render('--set', 'authorization.tailscale.isolationManaged=true')
        self.assertNotEqual(missing.returncode, 0)
        wrong = self.render(*ISOLATION, '--set', 'authorization.tailscale.traefikNamespace=other')
        self.assertNotEqual(wrong.returncode, 0)


if __name__ == '__main__':
    unittest.main()
