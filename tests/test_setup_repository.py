"""Test pinned checkout and ephemeral Git credentials without network access."""
import os
import base64
import http.server
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASH = r'C:\Program Files\Git\bin\bash.exe' if os.name == 'nt' else shutil.which('bash')
COMMIT = 'a' * 40


class RepositorySetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / 'home'
        self.home.mkdir()
        self.bin = Path(self.tmp.name) / 'bin'
        self.bin.mkdir()
        self.trace = Path(self.tmp.name) / 'trace'
        self.stub('python3', '''read -r token
        [[ $token == test-token ]] || exit 9
        if env | grep -q test-token; then exit 10; fi
        shift
        exec git "$@"''')
        self.stub('git', '''echo "$*" >> "$TRACE"
        if [[ $1 == clone ]]; then mkdir -p "${@: -1}/.git"; exit 0; fi
        shift 2
        case $1 in
          remote) echo 'https://github.com/hehmde-lab/home-platform.git' ;;
          status) [[ ${TEST_DIRTY:-} ]] && echo '?? file'; true ;;
          merge-base) [[ ! ${TEST_NOT_ANCESTOR:-} ]] ;;
          rev-parse) printf '%s\\n' "$TEST_COMMIT" ;;
        esac''')
        self.script = Path(self.tmp.name) / 'setup-repository.sh'
        (Path(self.tmp.name) / 'github-auth-git.py').touch()
        source = (ROOT / 'scripts/setup-repository.sh').read_text(encoding='utf8')
        source = source.replace('[[ $EUID -ne 0 ]]', 'true').replace('[[ -t 0 ]]', 'true')
        self.script.write_text(source, encoding='utf8')

    def tearDown(self):
        self.tmp.cleanup()

    def stub(self, name, body):
        path = self.bin / name
        path.write_text('#!/usr/bin/env bash\n' + body + '\n', encoding='utf8')
        path.chmod(0o755)

    def run_script(self, *args, **extra):
        env = dict(os.environ, TEST_HOME=self.home.as_posix(), TEST_BIN=self.bin.as_posix(),
                   TEST_COMMIT=COMMIT, TRACE=self.trace.as_posix(), **extra)
        prefix = ('TEST_HOME=$(cygpath -u "$TEST_HOME"); TEST_BIN=$(cygpath -u "$TEST_BIN"); '
                  if os.name == 'nt' else '')
        result = subprocess.run([BASH, '-c', prefix + 'export HOME="$TEST_HOME" PATH="$TEST_BIN:$PATH"; bash "$@"',
                                 '_', self.script.as_posix(), *args], input=b'test-token\n',
                                capture_output=True, env=env)
        result.stdout = result.stdout.decode()
        result.stderr = result.stderr.decode()
        return result

    def test_invalid_pin_does_not_prompt_or_call_git(self):
        self.assertNotEqual(self.run_script('--checkout', 'main').returncode, 0)
        self.assertFalse(self.trace.exists())

    def test_checkout_token_stays_out_of_output_environment_and_arguments(self):
        result = self.run_script('--checkout', COMMIT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        trace = self.trace.read_text()
        self.assertIn('switch --detach ' + COMMIT, trace)
        self.assertNotIn('test-token', trace + result.stdout + result.stderr)

    def test_clean_existing_checkout_needs_no_token_and_dirty_checkout_stops(self):
        self.assertEqual(self.run_script('--checkout', COMMIT).returncode, 0)
        self.trace.unlink()
        self.assertEqual(self.run_script('--checkout', COMMIT).returncode, 0)
        self.assertNotIn('fetch', self.trace.read_text())
        self.trace.unlink()
        result = self.run_script('--checkout', COMMIT, TEST_DIRTY='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('local changes', result.stderr)
        self.assertNotIn('fetch', self.trace.read_text())

    def test_commit_outside_main_is_rejected(self):
        result = self.run_script('--checkout', COMMIT, TEST_NOT_ANCESTOR='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not on the fetched main branch', result.stderr)
        self.assertNotIn('switch --detach', self.trace.read_text())

    def test_real_git_askpass_receives_inherited_fd(self):
        if not hasattr(os, 'memfd_create'):
            self.skipTest('Linux memfd required')
        class Handler(http.server.BaseHTTPRequestHandler):
            authenticated = False
            def do_GET(self):
                expected = 'Basic ' + base64.b64encode(b'x-access-token:test-token').decode()
                if self.headers.get('Authorization') == expected:
                    Handler.authenticated = True
                    self.send_response(404)
                else:
                    self.send_response(401)
                    self.send_header('WWW-Authenticate', 'Basic realm="test"')
                self.end_headers()
            def log_message(self, *_):
                pass
        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host = '127.0.0.1:' + str(server.server_port)
            helper = (ROOT / 'scripts/github-auth-git.py').read_text(encoding='utf8')
            helper = helper.replace('https://github.com', 'http://' + host)
            helper = helper.replace('https://x-access-token@github.com', 'http://x-access-token@' + host)
            askpass = Path(self.tmp.name) / 'auth-git.py'
            askpass.write_text(helper + '\n', encoding='utf8')
            result = subprocess.run([sys.executable, str(askpass), 'ls-remote', 'http://' + host + '/repo.git'],
                                    input='test-token\n', timeout=15, capture_output=True, text=True)
            self.assertTrue(Handler.authenticated, result.stderr)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
