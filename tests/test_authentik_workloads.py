import pathlib
import subprocess
import unittest

import yaml


CHART = pathlib.Path(__file__).resolve().parents[1] / 'helm' / 'home-platform'


class AuthentikWorkloadTest(unittest.TestCase):
    def test_optional_workloads_use_retained_storage_and_restricted_credentials(self):
        result = subprocess.run(['helm', 'template', 'platform', str(CHART), '--namespace', 'platform',
                                 '--set', 'identity.authentik.enabled=true',
                                 '--set', 'identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net',
                                 '--set', 'identity.authentik.directory.enabled=true'],
                                check=True, capture_output=True, text=True)
        resources = [item for item in yaml.safe_load_all(result.stdout) if item]
        resource = lambda kind, name: next(r for r in resources if r['kind'] == kind and r['metadata']['name'] == name)
        self.assertEqual(resource('PersistentVolume', 'platform-authentik-postgres')['spec']['persistentVolumeReclaimPolicy'], 'Retain')
        for name in ('platform-authentik-server', 'platform-authentik-worker', 'platform-authentik-postgres'):
            spec = resource('Deployment', name)['spec']['template']['spec']
            self.assertFalse(spec['automountServiceAccountToken'])
            self.assertFalse(spec['containers'][0]['securityContext']['allowPrivilegeEscalation'])
        policy = resource('NetworkPolicy', 'platform-authentik-postgres')['spec']
        self.assertEqual(policy['policyTypes'], ['Ingress', 'Egress'])
        self.assertEqual(policy['egress'], [])
        self.assertFalse(any(r['kind'] == 'Ingress' and 'authentik' in r['metadata']['name'] for r in resources))
        config = resource('ConfigMap', 'platform-authentik-directory')['data']['nginx.conf']
        self.assertIn('location = /api/v3/core/users/', config)
        self.assertIn('limit_except GET', config)
        self.assertIn('access_log off;', config)
        self.assertIn('proxy_pass http://127.0.0.1:9000;', config)
        service = resource('Service', 'platform-authentik-directory')
        self.assertEqual(service['spec']['ports'][0]['port'], 443)
        self.assertEqual(service['spec']['selector']['app'], 'platform-authentik-server')
        server_pod = resource('Deployment', 'platform-authentik-server')['spec']['template']['spec']
        self.assertEqual({container['name'] for container in server_pod['containers']}, {'authentik', 'directory-proxy'})
        egress = resource('NetworkPolicy', 'platform-directory-client')['spec']
        self.assertEqual(egress['egress'][0]['ports'][0]['port'], 8443)
        self.assertEqual(egress['egress'][0]['to'][0]['podSelector']['matchLabels']['app'], 'platform-authentik-server')
        server = resource('NetworkPolicy', 'platform-authentik-server')['spec']
        self.assertTrue(any(peer.get('podSelector', {}).get('matchLabels', {}).get('app.kubernetes.io/component') == 'backend'
                            for rule in server['ingress'] for peer in rule['from']))
        blueprint = resource('ConfigMap', 'platform-authentik-blueprint')['data']['gugum.yaml']
        for value in ('authentik_policies.policybinding', 'group: !KeyOf gugum-users', 'gugum-forward-auth',
                      'not_configured_action: configure', 'default-authenticator-totp-setup'):
            self.assertIn(value, blueprint)
        class BlueprintLoader(yaml.SafeLoader):
            pass
        BlueprintLoader.add_multi_constructor('!', lambda loader, tag, node:
            loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else loader.construct_scalar(node))
        parsed = yaml.load(blueprint, Loader=BlueprintLoader)
        self.assertEqual(parsed['version'], 1)
        binding = next(entry for entry in parsed['entries'] if entry['model'] == 'authentik_policies.policybinding')
        self.assertEqual(binding['attrs']['group'], 'gugum-users')
        self.assertEqual(binding['identifiers']['target'], 'gugum-app')
        provider = next(entry for entry in parsed['entries'] if entry['model'] == 'authentik_providers_proxy.proxyprovider')
        self.assertEqual(provider['attrs']['mode'], 'forward_single')
        self.assertEqual(provider['attrs']['external_host'], 'https://platform-gateway.tail1234.ts.net')
        outpost = next(entry for entry in parsed['entries'] if entry['model'] == 'authentik_outposts.outpost')
        self.assertEqual(outpost['attrs']['providers'], ['gugum-provider'])
        mfa = next(entry for entry in parsed['entries'] if entry['model'] == 'authentik_stages_authenticator_validate.authenticatorvalidatestage')
        self.assertEqual(mfa['attrs']['not_configured_action'], 'configure')
        self.assertEqual(mfa['attrs']['configuration_stages'][0][1][1], 'default-authenticator-totp-setup')
        worker = resource('Deployment', 'platform-authentik-worker')['spec']['template']['spec']
        self.assertEqual(worker['volumes'][0]['configMap']['name'], 'platform-authentik-blueprint')

    def test_gateway_requires_explicit_policy_setup_and_replaces_identity_headers(self):
        args = ['helm', 'template', 'platform', str(CHART), '--namespace', 'platform',
                '--set', 'identity.authentik.enabled=true', '--set', 'authorization.enabled=true',
                '--set', 'identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net',
                '--set', 'authorization.domain=platform-gateway.tail1234.ts.net',
                '--set', 'authorization.authHost=platform-gateway.tail1234.ts.net',
                '--set', 'authorization.tailscale.enabled=true',
                '--set', 'authorization.tailscale.httpsIngress=true',
                '--set', 'authorization.tailscale.isolationAcknowledged=true',
                '--set', 'authorization.smtp.address=submissions://smtp.example.com:465',
                '--set', 'authorization.smtp.sender=auth@example.com',
                '--set', 'authorization.smtp.username=auth@example.com']
        denied = subprocess.run(args, capture_output=True, text=True)
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn('policyConfigured', denied.stderr)
        rendered = subprocess.run(args + ['--set', 'identity.authentik.policyConfigured=true'],
                                  check=True, capture_output=True, text=True)
        resources = [r for r in yaml.safe_load_all(rendered.stdout) if r]
        resource = lambda kind, name: next(r for r in resources if r['kind'] == kind and r['metadata']['name'] == name)
        forward = resource('Middleware', 'platform-forward-auth')['spec']['forwardAuth']
        self.assertIn('/outpost.goauthentik.io/auth/traefik', forward['address'])
        self.assertEqual(forward['authResponseHeaders'], ['X-authentik-uid', 'X-authentik-groups', 'X-authentik-email', 'X-authentik-name'])
        cleared = resource('Middleware', 'platform-clear-identity')['spec']['headers']['customRequestHeaders']
        for header in forward['authResponseHeaders']:
            self.assertEqual(cleared[header], '')
        self.assertFalse(any(r['kind'] == 'Deployment' and r['metadata']['name'] == 'platform-authelia' for r in resources))


if __name__ == '__main__':
    unittest.main()
