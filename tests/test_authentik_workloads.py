import pathlib
import subprocess
import unittest

import yaml


CHART = pathlib.Path(__file__).resolve().parents[1] / 'helm' / 'home-platform'


class AuthentikWorkloadTest(unittest.TestCase):
    def test_optional_workloads_use_retained_storage_and_restricted_credentials(self):
        result = subprocess.run(['helm', 'template', 'platform', str(CHART), '--namespace', 'platform',
                                 '--set', 'identity.authentik.enabled=true',
                                 '--set', 'identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net'],
                                check=True, capture_output=True, text=True)
        resources = [item for item in yaml.safe_load_all(result.stdout) if item]
        resource = lambda kind, name: next(r for r in resources if r['kind'] == kind and r['metadata']['name'] == name)
        self.assertEqual(resource('PersistentVolume', 'platform-postgres-data')['spec']['persistentVolumeReclaimPolicy'], 'Retain')
        for name in ('platform-authentik-server', 'platform-authentik-worker', 'postgres'):
            spec = resource('Deployment', name)['spec']['template']['spec']
            self.assertFalse(spec['automountServiceAccountToken'])
            self.assertFalse(spec['containers'][0]['securityContext']['allowPrivilegeEscalation'])
        policy = resource('NetworkPolicy', 'postgres-clients')['spec']
        self.assertEqual(policy['policyTypes'], ['Ingress'])
        self.assertEqual(len([r for r in resources if r['kind'] == 'Deployment' and r['metadata']['name'] == 'postgres']), 1)
        self.assertFalse(any(r['kind'] == 'Ingress' and 'authentik' in r['metadata']['name'] for r in resources))
        server_pod = resource('Deployment', 'platform-authentik-server')['spec']['template']['spec']
        self.assertEqual([container['name'] for container in server_pod['containers']], ['authentik'])
        startup = server_pod['containers'][0]['startupProbe']
        self.assertEqual(startup['httpGet']['path'], '/-/health/live/')
        self.assertGreaterEqual(startup['periodSeconds'] * startup['failureThreshold'], 600)
        self.assertFalse(any(r['metadata']['name'] in ('platform-authentik-directory', 'platform-directory-client')
                             for r in resources))
        server = resource('NetworkPolicy', 'platform-authentik-server')['spec']
        self.assertFalse(any(port.get('port') == 8443 for rule in server['ingress'] for port in rule['ports']))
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
        server_env = resource('Deployment', 'platform-authentik-server')['spec']['template']['spec']['containers'][0]['env']
        self.assertFalse(any(item['name'].startswith('AUTHENTIK_BOOTSTRAP_') for item in server_env))
        worker = resource('Deployment', 'platform-authentik-worker')['spec']['template']['spec']
        self.assertEqual(worker['volumes'][0]['configMap']['name'], 'platform-authentik-blueprint')
        env = {item['name']: item for item in worker['containers'][0]['env']}
        for name, key in [('AUTHENTIK_BOOTSTRAP_PASSWORD_HASH', 'bootstrap-password-hash'),
                          ('AUTHENTIK_BOOTSTRAP_EMAIL', 'bootstrap-email')]:
            self.assertEqual(env[name]['valueFrom']['secretKeyRef'],
                             {'name': 'platform-authentik', 'key': key, 'optional': True})
            self.assertNotIn('value', env[name])

    def test_automated_bootstrap_uses_restricted_identity_and_storage(self):
        result = subprocess.run(['helm', 'template', 'home-platform', str(CHART), '--namespace', 'platform',
                                 '--set', 'identity.authentik.enabled=true',
                                 '--set', 'identity.authentik.bootstrap.automated=true',
                                 '--set', 'identity.authentik.bootstrap.apiEndpoints[0].address=10.43.0.1',
                                 '--set', 'identity.authentik.bootstrap.apiEndpoints[0].port=443',
                                 '--set', 'identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net'],
                                check=True, capture_output=True, text=True)
        resources = [item for item in yaml.safe_load_all(result.stdout) if item]
        resource = lambda kind, name: next(r for r in resources if r['kind'] == kind and r['metadata']['name'] == name)
        job = resource('Job', 'platform-authentik-bootstrap-1')['spec']['template']['spec']
        self.assertEqual(job['serviceAccountName'], 'platform-authentik-bootstrap')
        self.assertEqual(job['securityContext']['runAsUser'], 999)
        network = resource('NetworkPolicy', 'platform-authentik-bootstrap')['spec']
        self.assertEqual(network['policyTypes'], ['Ingress', 'Egress'])
        self.assertEqual(network['ingress'], [])
        self.assertEqual(network['egress'][2]['to'][0]['ipBlock']['cidr'], '10.43.0.1/32')
        self.assertFalse(any(v['name'] == 'data' for v in job['volumes']))
        worker = resource('Deployment', 'platform-authentik-worker')['spec']['template']['spec']['containers'][0]
        env = {entry['name']: entry for entry in worker['env']}
        self.assertFalse(env['AUTHENTIK_BOOTSTRAP_PASSWORD_HASH']['valueFrom']['secretKeyRef']['optional'])
        rules = resource('Role', 'platform-authentik-bootstrap')['rules']
        self.assertEqual(next(r for r in rules if r['verbs'] == ['get'] and r['resources'] == ['secrets'])['resourceNames'], ['platform-authentik'])
        policy = resource('ValidatingAdmissionPolicy', 'platform-protect-bootstrap')
        self.assertIn("request.operation == 'CREATE'", policy['spec']['validations'][0]['expression'])
        self.assertIn("object.immutable", policy['spec']['validations'][0]['expression'])
        restrict = resource('ValidatingAdmissionPolicy', 'platform-authentik-bootstrap-restrict')
        self.assertIn("object.metadata.name == 'platform-authentik'", restrict['spec']['validations'][0]['expression'])
        self.assertIn('platform-authentik-bootstrap', resource('ValidatingAdmissionPolicy', 'platform-authentik-bootstrap-identity')['spec']['matchConditions'][0]['expression'])
        code = resource('ConfigMap', 'platform-authentik-bootstrap-code')['data']['bootstrap.py']
        self.assertIn('verify_guards()', code)
        self.assertNotIn('bootstrap-admin-password:', result.stdout)

    def test_automated_bootstrap_requires_known_api_endpoints(self):
        result = subprocess.run(['helm', 'template', 'home-platform', str(CHART), '--namespace', 'platform',
                                 '--set', 'identity.authentik.enabled=true',
                                 '--set', 'identity.authentik.bootstrap.automated=true',
                                 '--set', 'identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net'],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('requires Kubernetes API Service and Endpoints discovery', result.stderr)

    def test_gateway_requires_explicit_policy_setup_and_replaces_identity_headers(self):
        args = ['helm', 'template', 'platform', str(CHART), '--namespace', 'platform',
                '--set', 'identity.authentik.enabled=true', '--set', 'authorization.enabled=true',
                '--set', 'identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net',
                '--set', 'authorization.domain=platform-gateway.tail1234.ts.net',
                '--set', 'authorization.authHost=platform-gateway.tail1234.ts.net',
                '--set', 'authorization.tailscale.enabled=true',
                '--set', 'authorization.tailscale.httpsIngress=true',
                '--set', 'authorization.tailscale.isolationAcknowledged=true',
                '--set', 'authorization.tailscale.isolationManaged=true']
        denied = subprocess.run(args, capture_output=True, text=True)
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn('policyConfigured', denied.stderr)
        rendered = subprocess.run(args + ['--set', 'identity.authentik.policyConfigured=true'],
                                  check=True, capture_output=True, text=True)
        resources = [r for r in yaml.safe_load_all(rendered.stdout) if r]
        self.assertEqual(len([r for r in resources if r['kind'] == 'ProxyGroup' and r['metadata']['name'] == 'platform-gateway']), 1)
        staged = subprocess.run(args + ['--set', 'identity.authentik.policyConfigured=true',
                                        '--set', 'authorization.tailscale.publishIngress=false'],
                                check=True, capture_output=True, text=True)
        staged_resources = [r for r in yaml.safe_load_all(staged.stdout) if r]
        self.assertFalse(any(r['metadata']['name'] == 'platform-tailscale-gateway' for r in staged_resources))
        self.assertTrue(any(r['metadata']['name'] == 'platform-authentik-portal' for r in staged_resources))
        resource = lambda kind, name: next(r for r in resources if r['kind'] == kind and r['metadata']['name'] == name)
        forward = resource('Middleware', 'platform-forward-auth')['spec']['forwardAuth']
        self.assertIn('/outpost.goauthentik.io/auth/traefik', forward['address'])
        self.assertEqual(forward['authResponseHeaders'], ['X-authentik-uid', 'X-authentik-groups', 'X-authentik-email', 'X-authentik-name'])
        cleared = resource('Middleware', 'platform-clear-identity')['spec']['headers']['customRequestHeaders']
        for header in forward['authResponseHeaders']:
            self.assertEqual(cleared[header], '')

    def test_bootstrap_guard_probe_exceptions_apply_only_to_exact_dry_runs(self):
        args = ['helm', 'template', 'home-platform', str(CHART), '--namespace', 'platform',
                '--set', 'identity.authentik.enabled=true', '--set', 'identity.authentik.bootstrap.automated=true',
                '--set', 'identity.authentik.bootstrap.apiEndpoints[0].address=10.43.0.1',
                '--set', 'identity.authentik.bootstrap.apiEndpoints[0].port=443',
                '--set', 'identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net',
                '--set', 'identity.authentik.policyConfigured=true', '--set', 'authorization.enabled=true',
                '--set', 'authorization.domain=platform-gateway.tail1234.ts.net',
                '--set', 'authorization.authHost=platform-gateway.tail1234.ts.net',
                '--set', 'authorization.tailscale.enabled=true', '--set', 'authorization.tailscale.httpsIngress=true',
                '--set', 'authorization.tailscale.isolationAcknowledged=true']
        result = subprocess.run(args, check=True, capture_output=True, text=True)
        resources = [r for r in yaml.safe_load_all(result.stdout) if r]
        for policy, probe, resource, name in [
                ('platform-protect-credentials', 'bootstrap-secret-dry-run-probe', 'secrets', 'bootstrap-denied-probe'),
                ('platform-protect-workloads', 'bootstrap-identity-dry-run-probe', 'configmaps', 'platform-bootstrap')]:
            obj = next(r for r in resources if r['kind'] == 'ValidatingAdmissionPolicy' and r['metadata']['name'] == policy)
            expr = next(x['expression'] for x in obj['spec']['matchConditions'] if x['name'] == probe)
            for term in ('request.operation == \'CREATE\'', "request.namespace == 'platform'",
                         "request.userInfo.username == 'system:serviceaccount:platform:platform-authentik-bootstrap'",
                         'has(request.dryRun)', 'request.dryRun == true',
                         f"request.resource.resource == '{resource}'", f"object.metadata.name == '{name}'"):
                self.assertIn(term, expr)
        workload = next(r for r in resources if r['kind'] == 'ValidatingAdmissionPolicy'
                        and r['metadata']['name'] == 'platform-protect-workloads')
        identity = next(r for r in resources if r['kind'] == 'ValidatingAdmissionPolicy'
                        and r['metadata']['name'] == 'platform-protect-bootstrap')
        # Real bootstrap identity creation is no broader than the independent
        # immutable identity guard, and is restricted to ConfigMaps.
        allowed = workload['spec']['validations'][0]['expression'].split(' || ', 1)[1]
        self.assertEqual(allowed.replace(" && request.resource.resource == 'configmaps'", ''),
                         identity['spec']['validations'][0]['expression'].split(' || ', 1)[1])
        self.assertFalse(any(r['kind'] == 'Deployment' and r['metadata']['name'] == 'platform-authelia' for r in resources))


if __name__ == '__main__':
    unittest.main()
