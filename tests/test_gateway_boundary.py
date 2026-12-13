import pathlib
import subprocess
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
CHART = ROOT / 'helm' / 'home-platform'
FIXTURE = ROOT / 'tests' / 'gateway-neutral-values.yaml'
BASE = ['helm', 'template', 'platform', str(CHART), '--namespace', 'platform']
AUTH = ['--set', 'identity.authentik.enabled=true', '--set', 'identity.authentik.policyConfigured=true',
        '--set', 'identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net',
        '--set', 'authorization.enabled=true', '--set', 'authorization.domain=platform-gateway.tail1234.ts.net',
        '--set', 'authorization.authHost=platform-gateway.tail1234.ts.net',
        '--set', 'authorization.tailscale.enabled=true', '--set', 'authorization.tailscale.httpsIngress=true',
        '--set', 'authorization.tailscale.isolationAcknowledged=true']

class GatewayBoundaryTest(unittest.TestCase):
    def render(self, *args):
        return subprocess.run(BASE + list(args), capture_output=True, text=True)

    def test_missing_application_declaration_fails(self):
        result = self.render(*AUTH)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('applicationNamespace is required', result.stderr)

    def test_media_is_opt_in_and_prefix_is_preserved(self):
        args = [*AUTH, '-f', str(FIXTURE)]
        enabled = self.render(*args)
        self.assertEqual(enabled.returncode, 0, enabled.stderr)
        resources = [x for x in yaml.safe_load_all(enabled.stdout) if x]
        get = lambda kind, name: next(x for x in resources if x['kind'] == kind and x['metadata']['name'] == name)
        path = get('Ingress', 'platform-signed-media')['spec']['rules'][0]['http']['paths'][0]
        self.assertEqual(path['path'], '/media')
        self.assertEqual(path['backend']['service'], {'name': 'silo', 'port': {'number': 9000}})
        self.assertEqual(get('Middleware', 'platform-strip-media')['spec']['stripPrefix']['prefixes'], ['/media'])
        disabled = self.render(*args, '--set', 'authorization.signedMedia.enabled=false')
        self.assertEqual(disabled.returncode, 0, disabled.stderr)
        self.assertNotIn('platform-signed-media', disabled.stdout)
        self.assertNotIn('platform-strip-media', disabled.stdout)
        self.assertNotIn('gugum', enabled.stdout.lower())

    def test_application_blueprint_is_projected_without_managing_outpost(self):
        result = self.render(*AUTH, '-f', str(FIXTURE), '--set', 'identity.authentik.applicationBlueprintConfigMap=example-blueprint')
        self.assertEqual(result.returncode, 0, result.stderr)
        resources = [x for x in yaml.safe_load_all(result.stdout) if x]
        blueprint = next(x for x in resources if x['kind'] == 'ConfigMap' and x['metadata']['name'] == 'platform-authentik-blueprint')['data']['platform-mfa.yaml']
        self.assertIn('not_configured_action: configure', blueprint)
        self.assertNotIn('authentik_outposts.outpost', blueprint)
        worker = next(x for x in resources if x['kind'] == 'Deployment' and x['metadata']['name'] == 'platform-authentik-worker')
        sources = worker['spec']['template']['spec']['volumes'][0]['projected']['sources']
        self.assertEqual([x['configMap']['name'] for x in sources], ['platform-authentik-blueprint', 'example-blueprint'])

    def test_authelia_rejects_bypass(self):
        args = ['-f', str(FIXTURE), '--set', 'authorization.enabled=true',
                '--set', 'authorization.domain=lab.example', '--set', 'authorization.authHost=auth.lab.example',
                '--set', 'authorization.tlsSecretName=platform-tls',
                '--set', 'authorization.smtp.address=submissions://smtp.example.com:465',
                '--set', 'authorization.smtp.sender=auth@example.com', '--set', 'authorization.smtp.username=auth']
        result = self.render(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        resources = [x for x in yaml.safe_load_all(result.stdout) if x]
        config = next(x for x in resources if x['kind'] == 'ConfigMap' and x['metadata']['name'] == 'platform-authelia-config')
        self.assertEqual(yaml.safe_load(config['data']['configuration.yml'])['access_control']['default_policy'], 'deny')
        invalid = self.render(*args, '--set', 'authorization.autheliaRules[0].policy=bypass')
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn('may only deny or require two_factor', invalid.stderr)

if __name__ == '__main__':
    unittest.main()
