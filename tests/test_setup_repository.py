"""Test Pi checkout bootstrap without network access or real SSH keys."""
import os
import shutil
import subprocess
import tempfile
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
        self.stub('ssh', 'exit 0')
        self.stub('ssh-keygen', '''if [[ $1 == -y ]]; then
          echo 'ssh-ed25519 FAKE public'
        else
          while [[ $# -gt 0 ]]; do [[ $1 == -f ]] && { path=$2; break; }; shift; done
          echo private > "$path"
          echo 'ssh-ed25519 FAKE public' > "$path.pub"
        fi''')
        self.stub('git', '''echo "$*" >> "$TRACE"
        if [[ $1 == clone ]]; then mkdir -p "${@: -1}/.git"; exit 0; fi
        shift 2
        case $1 in
          remote) echo 'git@github.com:hehmde-lab/home-platform.git' ;;
          status) [[ ${TEST_DIRTY:-} ]] && echo '?? file'; true ;;
          merge-base) [[ ! ${TEST_NOT_ANCESTOR:-} ]] ;;
          rev-parse) printf '%s\\n' "$TEST_COMMIT" ;;
        esac''')
        self.script = Path(self.tmp.name) / 'setup-repository.sh'
        source = (ROOT / 'scripts/setup-repository.sh').read_text(encoding='utf8')
        self.script.write_text(source.replace('[[ $EUID -ne 0 ]]', 'true'), encoding='utf8')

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
        return subprocess.run([BASH, '-c', prefix + 'export HOME="$TEST_HOME" PATH="$TEST_BIN:$PATH"; bash "$@"',
                               '_', self.script.as_posix(), *args], capture_output=True, text=True, env=env)

    def test_prepare_reuses_key_and_pins_host(self):
        self.assertEqual(self.run_script('--prepare').returncode, 0)
        key = self.home / '.ssh/home-platform-deploy'
        self.assertTrue(key.exists())
        self.assertEqual(self.run_script('--prepare').returncode, 0)
        self.assertIn('github.com ssh-ed25519 ', (self.home / '.ssh/home-platform-github-known-hosts').read_text())

    def test_rejects_changed_host_key_and_invalid_commit(self):
        self.assertEqual(self.run_script('--prepare').returncode, 0)
        (self.home / '.ssh/home-platform-github-known-hosts').write_text('different\n')
        self.assertNotEqual(self.run_script('--checkout', COMMIT).returncode, 0)
        self.assertNotEqual(self.run_script('--checkout', 'main').returncode, 0)
        self.assertFalse(self.trace.exists())

    def test_checkout_is_pinned_and_refuses_dirty_updates(self):
        result = self.run_script('--checkout', COMMIT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('switch --detach ' + COMMIT, self.trace.read_text())
        self.trace.unlink()
        result = self.run_script('--checkout', COMMIT, TEST_DIRTY='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('local changes', result.stderr)
        self.assertNotIn('switch --detach', self.trace.read_text())

    def test_commit_outside_main_is_rejected(self):
        result = self.run_script('--checkout', COMMIT, TEST_NOT_ANCESTOR='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not on the fetched main branch', result.stderr)
        self.assertNotIn('switch --detach', self.trace.read_text())


if __name__ == '__main__':
    unittest.main()
