"""Safety properties of the opt-in authentik bootstrap Job."""
import base64
import hashlib
import io
import json
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.dict(os.environ, {'POD_NAMESPACE': 'platform', 'KUBERNETES_SERVICE_HOST': '127.0.0.1'}):
    spec = importlib.util.spec_from_file_location('authentik_bootstrap', ROOT / 'helm/home-platform/files/authentik-bootstrap.py')
    bootstrap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bootstrap)

class AuthentikBootstrapSafetyTests(unittest.TestCase):
    def test_generated_secret_hash_matches_password_without_exposing_values(self):
        calls = []
        def request(method, path, payload=None):
            calls.append((method, path, payload))
            return payload
        with tempfile.TemporaryDirectory() as data, patch.object(bootstrap, 'request', side_effect=request):
            secret = bootstrap.generate_secret(data)
        self.assertEqual(len(calls), 1)
        values = {key: base64.b64decode(value).decode() for key, value in secret['data'].items()}
        algorithm, iterations, salt, digest = values['bootstrap-password-hash'].split('$')
        self.assertEqual(algorithm, 'pbkdf2_sha256')
        self.assertEqual(int(iterations), 1000000)
        actual = hashlib.pbkdf2_hmac('sha256', values['bootstrap-admin-password'].encode(), salt.encode(), int(iterations))
        self.assertEqual(base64.b64encode(actual).decode(), digest)
        self.assertGreaterEqual(len(values['secret-key']), 64)
        self.assertGreaterEqual(len(values['postgres-password']), 64)
    def test_missing_secret_does_not_replace_existing_identity(self):
        with patch.object(bootstrap, 'request', side_effect=[None, {'data': {'administratorSubject': 'existing'}}]), \
             patch.object(bootstrap, 'generate_secret') as generate:
            with self.assertRaisesRegex(RuntimeError, 'restore credentials'):
                bootstrap.credentials(None)
            generate.assert_not_called()
    def test_existing_credentials_are_reused(self):
        secret = {'data': {key: base64.b64encode(value.encode()).decode() for key, value in
                           {'postgres-password': 'existing-db', 'secret-key': 'existing-key', 'bootstrap-password-hash': 'existing-hash'}.items()}}
        with patch.object(bootstrap, 'request', return_value=secret) as request:
            self.assertEqual(bootstrap.credentials('unused'), ('existing-db', 'existing-key'))
            request.assert_called_once_with('GET', bootstrap.SECRET_PATH)
    def test_existing_subject_never_silently_replaced_or_adopted(self):
        existing = {'immutable': True, 'metadata': {'labels': {'app.kubernetes.io/managed-by': 'Helm'},
                    'annotations': {'meta.helm.sh/release-name': 'home-platform', 'meta.helm.sh/release-namespace': 'platform'}},
                    'data': {'administratorSubject': 'a'*64}}
        with patch.object(bootstrap, 'request', return_value=existing) as request:
            bootstrap.configure_subject('a'*64, 'home-platform')
            request.assert_called_once()
        for mutated in ({**existing, 'data': {'administratorSubject': 'b'*64}},
                        {**existing, 'metadata': {}}, {**existing, 'immutable': False}):
            with self.subTest(mutated=mutated), patch.object(bootstrap, 'request', return_value=mutated):
                with self.assertRaisesRegex(RuntimeError, 'differs'):
                    bootstrap.configure_subject('a'*64, 'home-platform')
    def test_guard_accepts_only_the_specific_admission_denial(self):
        token = unittest.mock.mock_open(read_data='synthetic-token')
        valid = {'reason': 'Invalid', 'message': "ValidatingAdmissionPolicy 'expected' with binding 'expected' denied request: expected denial"}
        cases = [(422, valid, True), (403, valid, False), (422, {'reason': 'Invalid', 'message': 'unrelated'}, False),
                 (422, {'reason': 'Forbidden', 'message': valid['message']}, False), (500, valid, False)]
        for status, body, accepted in cases:
            with self.subTest(status=status, body=body), patch('builtins.open', token), \
                 patch.object(bootstrap.ssl, 'create_default_context'), \
                 patch.object(bootstrap.urllib.request, 'build_opener') as build:
                build.return_value.open.side_effect = urllib.error.HTTPError('https://test.invalid', status, 'synthetic', {}, io.BytesIO(json.dumps(body).encode()))
                if accepted:
                    bootstrap.require_guard('/synthetic', {}, 'expected', 'expected denial')
                else:
                    with self.assertRaisesRegex(RuntimeError, 'HTTP ' + str(status)):
                        bootstrap.require_guard('/synthetic', {}, 'expected', 'expected denial')
    def test_guard_rejects_successful_dry_run(self):
        token = unittest.mock.mock_open(read_data='synthetic-token')
        with patch('builtins.open', token), patch.object(bootstrap.ssl, 'create_default_context'), \
             patch.object(bootstrap.urllib.request, 'build_opener') as build:
            build.return_value.open.return_value.__enter__.return_value = object()
            with self.assertRaisesRegex(RuntimeError, 'not enforcing'):
                bootstrap.require_guard('/synthetic', {}, 'expected', 'expected denial')

    def test_main_verifies_guards_before_any_credential_access(self):
        with patch.object(bootstrap, 'verify_guards', side_effect=RuntimeError('denied')), \
             patch.object(bootstrap, 'credentials') as credentials:
            with self.assertRaisesRegex(RuntimeError, 'denied'):
                bootstrap.main()
            credentials.assert_not_called()

if __name__ == '__main__':
    unittest.main()
