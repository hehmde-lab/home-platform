import pathlib
import re
import subprocess
import unittest

import yaml


ROOT = pathlib.Path(__file__).resolve().parents[1]
CHART = ROOT / 'helm' / 'home-platform'
ARGS = [
    '--namespace', 'platform',
    '-f', str(ROOT / 'tests' / 'gateway-neutral-values.yaml'),
    '--set', 'authorization.enabled=true',
    '--set', 'authorization.domain=lab.example',
    '--set', 'authorization.authHost=auth.lab.example',
    '--set', 'authorization.tlsSecretName=platform-tls',
    '--set', 'authorization.smtp.address=submissions://smtp.example.com:465',
    '--set', 'authorization.smtp.sender=auth@example.com',
    '--set', 'authorization.smtp.username=auth@example.com',
    '--set', 'authorization.tailscale.enabled=true',
]


class GatewayChartTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = subprocess.run(['helm', 'template', 'gateway', str(CHART), *ARGS],
                                check=True, capture_output=True, text=True)
        cls.resources = [item for item in yaml.safe_load_all(result.stdout) if item]

    def resource(self, kind, name):
        return next(x for x in self.resources if x['kind'] == kind and x['metadata']['name'] == name)

    def test_tailscale_https_routes_use_one_host_and_fail_closed(self):
        args = [*ARGS, '--set', 'authorization.domain=platform-gateway.tail1234.ts.net',
                '--set', 'authorization.authHost=platform-gateway.tail1234.ts.net',
                '--set', 'authorization.tailscale.httpsIngress=true']
        denied = subprocess.run(['helm', 'template', 'gateway', str(CHART), *args], capture_output=True, text=True)
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn('isolated Traefik', denied.stderr)
        rendered = subprocess.run(['helm', 'template', 'gateway', str(CHART), *args,
                                   '--set', 'authorization.tailscale.isolationAcknowledged=true'],
                                  check=True, capture_output=True, text=True)
        resources = [item for item in yaml.safe_load_all(rendered.stdout) if item]
        def resource(kind, name):
            return next(r for r in resources if r['kind'] == kind and r['metadata']['name'] == name)
        gateway = resource('Ingress', 'platform-tailscale-gateway')
        self.assertEqual(gateway['spec']['ingressClassName'], 'tailscale')
        self.assertEqual(gateway['spec']['tls'][0]['hosts'], ['platform-gateway'])
        self.assertEqual(gateway['spec']['rules'][0]['http']['paths'][0]['backend']['service']['name'], 'traefik')
        for name in ('application-ui', 'application-api', 'platform-authelia-portal', 'platform-signed-media'):
            route = resource('Ingress', name)
            self.assertEqual(route['spec']['rules'][0]['host'], 'platform-gateway.tail1234.ts.net')
            self.assertNotIn('tls', route['spec'])
            self.assertEqual(route['metadata']['annotations']['traefik.ingress.kubernetes.io/router.entrypoints'], 'web')
        portal = resource('Ingress', 'platform-authelia-portal')
        self.assertEqual(portal['spec']['rules'][0]['http']['paths'][0]['path'], '/authelia')
        media = resource('Middleware', 'platform-strip-media')
        self.assertEqual(media['spec']['stripPrefix']['prefixes'], ['/media'])
        config = yaml.safe_load(resource('ConfigMap', 'platform-authelia-config')['data']['configuration.yml'])
        self.assertEqual(config['server']['address'], 'tcp://0.0.0.0:9091/authelia')
        forward = resource('Middleware', 'platform-forward-auth')['spec']['forwardAuth']['address']
        self.assertTrue(forward.endswith('/api/authz/forward-auth'))
        self.assertNotIn('/authelia/api/authz/', forward)
        pod = resource('Deployment', 'platform-authelia')['spec']['template']['spec']['containers'][0]
        self.assertEqual(pod['readinessProbe']['httpGet']['path'], '/api/health')
        self.assertEqual(config['session']['cookies'][0]['authelia_url'], 'https://platform-gateway.tail1234.ts.net/authelia')
        self.assertEqual(config['session']['cookies'][0]['domain'], 'platform-gateway.tail1234.ts.net')
        self.assertEqual(resource('Middleware', 'platform-clear-identity')['spec']['headers']['customRequestHeaders']['X-Forwarded-Proto'], 'https')
        admission = resource('ValidatingAdmissionPolicy', 'platform-protect-routing')
        expression = admission['spec']['validations'][0]['expression']
        for part in ('request.userInfo.groups', "request.operation == 'UPDATE'", "request.resource.resource == 'ingresses'",
                     "request.namespace == \"kube-system\"", "request.name == 'platform-tailscale-gateway'",
                     "request.userInfo.username == 'system:serviceaccount:tailscale:operator'", 'object.spec == oldObject.spec',
                     'object.metadata.labels == oldObject.metadata.labels',
                     'object.metadata.annotations == oldObject.metadata.annotations',
                     'object.metadata.ownerReferences == oldObject.metadata.ownerReferences',
                     "f != 'tailscale.com/ingress-pg-finalizer'"):
            self.assertIn(part, expression)
        wrong = subprocess.run(['helm', 'template', 'gateway', str(CHART), *args,
                                '--set', 'authorization.tailscale.isolationAcknowledged=true',
                                '--set', 'authorization.authHost=auth.tail1234.ts.net'], capture_output=True, text=True)
        self.assertNotEqual(wrong.returncode, 0)

    def test_protected_routes_are_authorized_before_rewrite(self):
        for name in ('application-ui', 'application-api'):
            route = self.resource('Ingress', name)
            chain = route['metadata']['annotations']['traefik.ingress.kubernetes.io/router.middlewares']
            self.assertLess(chain.index('platform-clear-identity'), chain.index('platform-forward-auth'))
            self.assertLess(chain.index('platform-forward-auth'), chain.index('platform-strip-application'))
            self.assertEqual(route['spec']['ingressClassName'], 'traefik')
            self.assertEqual(route['metadata']['namespace'], 'example')
            self.assertEqual(route['spec']['rules'][0]['host'], 'lab.example')
            self.assertEqual(route['spec']['tls'][0]['secretName'], 'platform-tls')
        route = self.resource('Ingress', 'application-api')
        chain = route['metadata']['annotations']['traefik.ingress.kubernetes.io/router.middlewares']
        self.assertLess(chain.index('platform-api-errors'), chain.index('platform-forward-auth'))
        self.assertLess(chain.index('platform-api-request'), chain.index('platform-forward-auth'))
        errors = self.resource('Middleware', 'platform-api-errors')['spec']['errors']
        self.assertEqual(errors['status'], ['302', '401', '403'])
        self.assertEqual(errors['statusRewrites'], {'302': 401})
        self.assertEqual(errors['service']['name'], 'platform-api-errors')

    def test_k3s_deployment_controller_can_create_replicasets(self):
        policy = self.resource('ValidatingAdmissionPolicy', 'platform-protect-pod-creation')
        expression = policy['spec']['validations'][0]['expression']
        self.assertIn('system:serviceaccount:kube-system:deployment-controller', expression)
        self.assertIn("request.resource.resource == 'replicasets'", expression)
        self.assertNotIn('system:serviceaccounts:kube-system', expression)

    def test_identity_and_capability_are_isolated(self):
        config = self.resource('ConfigMap', 'platform-authelia-config')['data']['configuration.yml']
        auth = yaml.safe_load(config)
        self.assertEqual(auth['access_control']['default_policy'], 'deny')
        self.assertEqual(auth['access_control']['rules'][0]['policy'], 'two_factor')
        media = self.resource('Ingress', 'platform-signed-media')
        self.assertEqual(media['spec']['rules'][0]['http']['paths'][0]['backend']['service']['name'], 'silo')
        self.assertEqual(self.resource('Middleware', 'platform-forward-auth')['spec']['forwardAuth']['authResponseHeaders'], ['Remote-User'])
        admission = self.resource('ValidatingAdmissionPolicy', 'platform-protect-routing')
        self.assertEqual(admission['spec']['failurePolicy'], 'Fail')
        self.assertIn('ingresses', admission['spec']['matchConstraints']['resourceRules'][0]['resources'])
        workloads = self.resource('ValidatingAdmissionPolicy', 'platform-protect-workloads')
        self.assertIn('deployments', workloads['spec']['matchConstraints']['resourceRules'][0]['resources'])
        pods = self.resource('ValidatingAdmissionPolicy', 'platform-deny-privileged-pods')
        expression = pods['spec']['validations'][0]['expression']
        for field in ('hostNetwork', 'hostPID', 'hostIPC', 'hostPath', 'hostPort', 'privileged', 'capabilities.add'):
            self.assertIn(field, expression)
        self.assertIn('NET_RAW', expression)
        self.assertIn('allowPrivilegeEscalation', expression)
        creators = self.resource('ValidatingAdmissionPolicy', 'platform-protect-pod-creation')
        self.assertIn('system:kube-controller-manager', creators['spec']['validations'][0]['expression'])
        self.assertIn('replicasets', creators['spec']['matchConstraints']['resourceRules'][1]['resources'])
        connect = self.resource('ValidatingAdmissionPolicy', 'platform-protect-pod-connect')
        self.assertEqual(connect['spec']['matchConstraints']['resourceRules'][0]['operations'], ['CONNECT'])
        self.assertIn('services/proxy', connect['spec']['matchConstraints']['resourceRules'][0]['resources'])
        secrets = self.resource('ValidatingAdmissionPolicy', 'platform-protect-credentials')
        self.assertIn('example-platform-secret', secrets['spec']['validations'][0]['expression'])

    def test_tailscale_reaches_only_traefik_and_workloads_only_accept_traefik(self):
        service = self.resource('Service', 'platform-tailscale-gateway')
        self.assertEqual(service['spec']['loadBalancerClass'], 'tailscale')
        self.assertEqual(service['spec']['selector']['app.kubernetes.io/name'], 'traefik')
        policy = self.resource('NetworkPolicy', 'platform-gateway-only')
        peer = policy['spec']['ingress'][0]['from'][0]
        self.assertEqual(peer['podSelector']['matchLabels']['app.kubernetes.io/name'], 'traefik')
        egress = self.resource('NetworkPolicy', 'platform-application-egress')
        self.assertEqual({p['ports'][0]['port'] for p in egress['spec']['egress']}, {53, 5432, 9000})

    def test_policy_allows_known_api_operations_and_denies_unknown(self):
        config = self.resource('ConfigMap', 'platform-authelia-config')['data']['configuration.yml']
        rules = yaml.safe_load(config)['access_control']['rules']

        def decision(method, path):
            for rule in rules:
                if method not in rule.get('methods', [method]):
                    continue
                if any(re.search(pattern, path) for pattern in rule['resources']):
                    return rule['policy']
            return 'deny'

        asset = '13d205ed-0047-47c6-9ba9-b74edeb35150'
        for method, path in [
            ('GET', '/example/api/auth/csrf'),
            ('GET', f'/example/api/collections/4/memories/2/assets/{asset}/download-url'),
            ('POST', f'/example/api/collections/4/memories/2/assets/{asset}/complete'),
            ('PUT', f'/example/api/collections/4/memories/2/assets/{asset}/upload'),
            ('DELETE', '/example/api/collections/4/access/9'),
            ('PATCH', '/example/api/collections/4/memories/2'),
        ]:
            self.assertEqual(decision(method, path), 'two_factor', path)
        for method, path in [('GET', '/example/api/admin'), ('PUT', '/example/api/users'),
                             ('POST', f'/example/api/collections/4/memories/2/assets/{asset}/upload'),
                             ('PUT', f'/example/api/collections/4/memories/2/assets/{asset}/upload/extra'),
                             ('POST', '/example/api/auth/login')]:
            self.assertEqual(decision(method, path), 'deny', path)

    def test_missing_required_configuration_fails(self):
        result = subprocess.run(['helm', 'template', 'gateway', str(CHART), '--set', 'authorization.enabled=true'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)

    def test_disabled_gateway_emits_no_authorization_resources(self):
        output = subprocess.run(['helm', 'template', 'platform', str(CHART), '--namespace', 'platform'],
                                check=True, capture_output=True, text=True).stdout
        resources = [r for r in yaml.safe_load_all(output) if r]
        self.assertFalse(any(r['metadata']['name'] == 'platform-authelia' for r in resources))
        self.assertEqual([r['metadata']['name'] for r in resources if r['kind'] == 'ValidatingAdmissionPolicy'], ['platform-protect-bootstrap'])

    def test_mismatched_platform_contract_fails_closed(self):
        for override in ('platform.namespace.name=other', 'postgres.name=other',
                         'silo.name=other', 'networkPolicy.enabled=false',
                         'postgres.service.port=9999'):
            result = subprocess.run(['helm', 'template', 'platform', str(CHART), *ARGS, '--set', override],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0, override)

    def test_application_provisioning_opens_shared_service_ingress(self):
        args = [
            '--namespace', 'example',
            '--set', 'infrastructure.name=example', '--set', 'infrastructure.namespace=example',
            '--set', 'infrastructure.credentialsSecretName=example-platform-secret',
            '--set', 'infrastructure.provisionerServiceAccountName=example-provisioner',
            '--set', 'infrastructure.database.enabled=true',
            '--set', 'infrastructure.database.name=family_service',
            '--set', 'infrastructure.database.username=example_app',
            '--set', 'infrastructure.database.collation=utf8mb4_0900_ai_ci',
            '--set', 'infrastructure.database.clientPodSelectors[0].app=backend',
            '--set', 'infrastructure.media.enabled=true', '--set', 'infrastructure.media.bucket=example-media',
            '--set', 'infrastructure.media.policyName=example-media', '--set', 'infrastructure.media.quota=1GB',
            '--set', 'infrastructure.media.clientPodSelectors[0].app=backend',
            '--set', 'infrastructure.media.clientPodSelectors[1].app=frontend',
        ]
        output = subprocess.run(['helm', 'template', 'example', str(ROOT / 'helm' / 'application'), *args],
                                check=True, capture_output=True, text=True).stdout
        rendered = [p for p in yaml.safe_load_all(output) if p]
        policies = [p for p in rendered if p['kind'] == 'NetworkPolicy']
        self.assertEqual({p['metadata']['name'] for p in policies}, {'example-postgres-access', 'example-silo-access'})
        for policy in policies:
            peers = policy['spec']['ingress'][0]['from']
            self.assertEqual(peers[0]['namespaceSelector']['matchLabels']['kubernetes.io/metadata.name'], 'example')
            self.assertEqual(peers[0]['podSelector']['matchLabels'], {'app': 'backend'})
            self.assertEqual(len(peers), 1 if policy['metadata']['name'] == 'example-postgres-access' else 2)
        silo = next(p for p in policies if p['metadata']['name'] == 'example-silo-access')
        self.assertEqual(silo['spec']['ingress'][0]['from'][1]['podSelector']['matchLabels'], {'app': 'frontend'})
        for job in (p for p in rendered if p['kind'] == 'Job'):
            spec = job['spec']['template']['spec']
            for container in spec['containers'] + spec.get('initContainers', []):
                self.assertIn('NET_RAW', container['securityContext']['capabilities']['drop'])
                self.assertFalse(container['securityContext']['allowPrivilegeEscalation'])

    def test_shared_platform_workloads_drop_raw_capability(self):
        output = subprocess.run(['helm', 'template', 'platform', str(ROOT / 'helm' / 'home-platform'),
                                 '--namespace', 'platform'], check=True, capture_output=True, text=True).stdout
        for deployment in (r for r in yaml.safe_load_all(output) if r and r['kind'] == 'Deployment'):
            spec = deployment['spec']['template']['spec']
            for container in spec['containers'] + spec.get('initContainers', []):
                security = container['securityContext']
                self.assertFalse(security['allowPrivilegeEscalation'])
                self.assertTrue({'NET_RAW', 'ALL'} & set(security['capabilities']['drop']))

    def test_pi_shared_service_policies_exclude_unselected_pods(self):
        output = subprocess.run(['helm', 'template', 'platform', str(CHART), '--namespace', 'platform',
                                 '-f', str(CHART / 'values-pi.yaml')], check=True, capture_output=True, text=True).stdout
        policies = {r['metadata']['name']: r for r in yaml.safe_load_all(output)
                    if r and r['kind'] == 'NetworkPolicy'}
        postgres = policies['postgres-clients']['spec']['ingress'][0]['from']
        silo = policies['silo-clients']['spec']['ingress'][0]['from']
        self.assertEqual(postgres, [{'podSelector': {'matchLabels': {'home-platform.hehmde.dev/postgres-client': 'true'}}}])
        self.assertTrue(all('podSelector' in peer for peer in silo))
        self.assertIn({'podSelector': {'matchLabels': {'home-platform.hehmde.dev/silo-client': 'true'}}}, silo)
        self.assertTrue(all(peer['podSelector']['matchLabels'] == {'app.kubernetes.io/name': 'traefik'}
                            for peer in silo if 'namespaceSelector' in peer))
        self.assertEqual(len(policies['silo-clients']['spec']['ingress']), 1)


if __name__ == '__main__':
    unittest.main()
