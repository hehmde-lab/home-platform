"""Safety properties of the opt-in authentik bootstrap Job."""
import base64
import contextlib
import hashlib
import io
import json
import importlib.util
import os
from pathlib import Path
import tempfile
import types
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

    def test_reconciler_secret_creation_uses_stdin_and_preserves_token_privacy(self):
        token = 'T' * 64
        calls = []
        def request(method, path, payload=None):
            calls.append((method, path, payload))
            return payload if method == 'POST' else None
        run = types.SimpleNamespace(returncode=0, stdout='RECONCILER_TOKEN:' + token + '\n', stderr='')
        with patch.object(bootstrap, 'request', side_effect=request), patch.object(bootstrap.subprocess, 'run', return_value=run) as execute:
            bootstrap.ensure_reconciler('db-password', 'secret-key')
        args, kwargs = execute.call_args
        self.assertNotIn(token, repr(args))
        self.assertNotIn(token, repr(kwargs['env']))
        self.assertEqual(json.loads(kwargs['input']), {'token': None})
        self.assertEqual(calls[1][2]['metadata']['labels']['home-platform.hehmde.dev/managed'], bootstrap.RECONCILER_MARK)
        self.assertEqual(base64.b64decode(calls[1][2]['data']['token']).decode(), token)

    def test_reconciler_secret_refuses_foreign_or_inconsistent_state(self):
        token = 'T' * 64
        foreign = {'type': 'Opaque', 'metadata': {}, 'data': {'token': base64.b64encode(token.encode()).decode()}}
        with patch.object(bootstrap, 'request', return_value=foreign), patch.object(bootstrap.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'not managed'):
                bootstrap.ensure_reconciler('db', 'key')
            run.assert_not_called()
        managed = {**foreign, 'metadata': {'labels': {'home-platform.hehmde.dev/managed': bootstrap.RECONCILER_MARK}}}
        failed = types.SimpleNamespace(returncode=1, stdout='', stderr='sensitive details')
        with patch.object(bootstrap, 'request', return_value=managed), patch.object(bootstrap.subprocess, 'run', return_value=failed):
            with self.assertRaisesRegex(RuntimeError, 'recovery procedure') as failure:
                bootstrap.ensure_reconciler('db', 'key')
            self.assertNotIn('sensitive details', str(failure.exception))
        mismatched = types.SimpleNamespace(returncode=0, stdout='RECONCILER_TOKEN:' + ('X' * 64) + '\n', stderr='')
        with patch.object(bootstrap, 'request', return_value=managed), patch.object(bootstrap.subprocess, 'run', return_value=mismatched):
            with self.assertRaisesRegex(RuntimeError, 'differ'):
                bootstrap.ensure_reconciler('db', 'key')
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

    def test_rerun_uses_retained_uid_after_administrator_rename(self):
        uid = 'a' * 64
        existing = {'immutable': True, 'metadata': {'labels': {'app.kubernetes.io/managed-by': 'Helm'},
                    'annotations': {'meta.helm.sh/release-name': 'home-platform', 'meta.helm.sh/release-namespace': 'platform'}},
                    'data': {'administratorSubject': uid}}
        with patch.dict(os.environ, {'HELM_RELEASE': 'home-platform'}), \
             patch.object(bootstrap, 'verify_guards'), patch.object(bootstrap, 'credentials', return_value=('db', 'key')), \
             patch.object(bootstrap, 'request', return_value=existing), \
             patch.object(bootstrap, 'authentik_uid', return_value=uid) as lookup, \
             patch.object(bootstrap, 'configure_subject') as configure, patch.object(bootstrap, 'ensure_reconciler'):
            bootstrap.main()
        lookup.assert_called_once_with('db', 'key', uid)
        configure.assert_called_once_with(uid, 'home-platform')

    def test_rerun_rejects_untrusted_or_changed_retained_identity(self):
        existing = {'immutable': False, 'metadata': {}, 'data': {'administratorSubject': 'a' * 64}}
        with patch.dict(os.environ, {'HELM_RELEASE': 'home-platform'}), \
             patch.object(bootstrap, 'verify_guards'), patch.object(bootstrap, 'credentials', return_value=('db', 'key')), \
             patch.object(bootstrap, 'request', return_value=existing), \
             patch.object(bootstrap, 'authentik_uid') as lookup:
            with self.assertRaisesRegex(RuntimeError, 'differs'):
                bootstrap.main()
            lookup.assert_not_called()

    def test_retained_uid_must_resolve_to_the_same_active_identity(self):
        uid = 'a' * 64
        existing = {'immutable': True, 'metadata': {'labels': {'app.kubernetes.io/managed-by': 'Helm'},
                    'annotations': {'meta.helm.sh/release-name': 'home-platform', 'meta.helm.sh/release-namespace': 'platform'}},
                    'data': {'administratorSubject': uid}}
        with patch.dict(os.environ, {'HELM_RELEASE': 'home-platform'}), \
             patch.object(bootstrap, 'verify_guards'), patch.object(bootstrap, 'credentials', return_value=('db', 'key')), \
             patch.object(bootstrap, 'request', return_value=existing), \
             patch.object(bootstrap, 'authentik_uid', return_value='b' * 64), \
             patch.object(bootstrap, 'configure_subject') as configure:
            with self.assertRaisesRegex(RuntimeError, 'identity differs'):
                bootstrap.main()
            configure.assert_not_called()

    def test_initial_outpost_host_preserves_other_fields_and_rejects_conflicts(self):
        origin = 'https://gateway.tail123.ts.net'
        for current, expected_saves, rejected in [('', 1, False), (origin, 0, False),
                                                   ('https://other.example', 0, True)]:
            with self.subTest(current=current):
                config = types.SimpleNamespace(authentik_host=current, other_setting='preserve-me')
                outpost = types.SimpleNamespace(config=config, save=unittest.mock.Mock())
                fake_model = types.SimpleNamespace(Outpost=types.SimpleNamespace(
                    objects=types.SimpleNamespace(get=lambda **kwargs: outpost)))
                def execute(command, *, env, **kwargs):
                    output = io.StringIO()
                    with patch.dict('sys.modules', {'authentik': types.ModuleType('authentik'),
                                                  'authentik.outposts': types.ModuleType('authentik.outposts'),
                                                  'authentik.outposts.models': fake_model}), \
                         patch.dict(os.environ, {'PLATFORM_BOOTSTRAP_ORIGIN': env['PLATFORM_BOOTSTRAP_ORIGIN']}), \
                         contextlib.redirect_stdout(output):
                        try:
                            exec(command[-1], {})
                            return types.SimpleNamespace(returncode=0, stdout=output.getvalue())
                        except SystemExit as exc:
                            return types.SimpleNamespace(returncode=exc.code, stdout=output.getvalue())
                with patch.object(bootstrap.subprocess, 'run', side_effect=execute):
                    if rejected:
                        with self.assertRaisesRegex(RuntimeError, 'host differs'):
                            bootstrap.ensure_initial_outpost_host('db', 'key', origin)
                    else:
                        bootstrap.ensure_initial_outpost_host('db', 'key', origin)
                self.assertEqual(outpost.save.call_count, expected_saves)
                self.assertEqual(outpost.config.other_setting, 'preserve-me')
                self.assertEqual(outpost.config.authentik_host, current if rejected else origin)

    def test_existing_identity_rerun_never_reconfigures_outpost(self):
        uid = 'a' * 64
        existing = {'immutable': True, 'metadata': {'labels': {'app.kubernetes.io/managed-by': 'Helm'},
                    'annotations': {'meta.helm.sh/release-name': 'home-platform', 'meta.helm.sh/release-namespace': 'platform'}},
                    'data': {'administratorSubject': uid}}
        with patch.dict(os.environ, {'HELM_RELEASE': 'home-platform'}), \
             patch.object(bootstrap, 'verify_guards'), patch.object(bootstrap, 'credentials', return_value=('db', 'key')), \
             patch.object(bootstrap, 'request', return_value=existing), \
             patch.object(bootstrap, 'authentik_uid', return_value=uid), \
             patch.object(bootstrap, 'ensure_initial_outpost_host') as host, \
             patch.object(bootstrap, 'configure_subject'), patch.object(bootstrap, 'ensure_reconciler'):
            bootstrap.main()
            host.assert_not_called()

    def test_first_bootstrap_sets_outpost_host_before_recording_identity(self):
        uid = 'a' * 64
        with patch.dict(os.environ, {'HELM_RELEASE': 'home-platform',
                                     'AUTHENTIK_WEB__BASE_URL': 'https://gateway.tail123.ts.net'}), \
             patch.object(bootstrap, 'verify_guards'), patch.object(bootstrap, 'credentials', return_value=('db', 'key')), \
             patch.object(bootstrap, 'request', return_value=None), \
             patch.object(bootstrap, 'authentik_uid', return_value=uid), \
             patch.object(bootstrap, 'ensure_initial_outpost_host') as host, \
             patch.object(bootstrap, 'configure_subject') as configure, patch.object(bootstrap, 'ensure_reconciler'):
            bootstrap.main()
            host.assert_called_once_with('db', 'key', 'https://gateway.tail123.ts.net')
            configure.assert_called_once_with(uid, 'home-platform')

if __name__ == '__main__':
    unittest.main()
