"""Verify that platform setup bootstraps the pinned repository before cluster changes."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASH = r'C:\Program Files\Git\bin\bash.exe' if os.name == 'nt' else shutil.which('bash')
COMMIT = 'a' * 40


class PlatformRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        (self.root / 'bin').mkdir()
        (self.root / 'staged/scripts').mkdir(parents=True)
        (self.home / 'home-platform/scripts').mkdir(parents=True)
        self.stub('getent', 'echo "hehmde:x:1000:1000::$TEST_HOME:/bin/bash"')
        self.stub('sudo', 'shift 3; "$@"')
        self.stub('git', '''case $3 in
          rev-parse) echo ''' + COMMIT + ''' ;;
          remote) echo 'https://github.com/hehmde-lab/home-platform.git' ;;
          status|merge-base) true ;;
          *) exit 1 ;;
        esac''')
        source = (ROOT / 'scripts/setup-home-platform.sh').read_text(encoding='utf8')
        source = source.replace('[[ $EUID -eq 0 ]]', 'true')
        self.script = self.root / 'staged/scripts/setup-home-platform.sh'
        self.script.write_text(source, encoding='utf8')
        (self.root / 'staged/scripts/setup-repository.sh').write_text(
            'echo "helper $*"\n[[ ! ${TEST_FAIL:-} ]]\n', encoding='utf8')
        (self.root / 'staged/scripts/github-auth-git.py').touch()
        (self.home / 'home-platform/scripts/setup-home-platform.sh').write_text(
            'echo "continued $*"\n', encoding='utf8')

    def tearDown(self):
        self.tmp.cleanup()

    def stub(self, name, body):
        path = self.root / 'bin' / name
        path.write_text('#!/usr/bin/env bash\n' + body + '\n', encoding='utf8')
        path.chmod(0o755)

    def run_setup(self, *args, **extra):
        env = dict(os.environ, SUDO_USER='hehmde', TEST_HOME=self.home.as_posix(),
                   TEST_BIN=(self.root / 'bin').as_posix(), **extra)
        prefix = ('TEST_HOME=$(cygpath -u "$TEST_HOME"); TEST_BIN=$(cygpath -u "$TEST_BIN"); '
                  if os.name == 'nt' else '')
        return subprocess.run([BASH, '-c', prefix + 'export TEST_HOME PATH="$TEST_BIN:$PATH"; bash "$@"',
                               '_', self.script.as_posix(), *args], env=env, capture_output=True, text=True)

    def test_first_setup_requires_explicit_pin(self):
        result = self.run_setup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('First setup requires --repository-commit', result.stderr)
        self.assertNotIn('helper ', result.stdout)

    def test_bootstraps_then_continues_from_pinned_checkout(self):
        result = self.run_setup('--repository-commit', COMMIT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('helper --checkout ' + COMMIT, result.stdout)
        self.assertIn('continued --repository-commit ' + COMMIT, result.stdout)

    def test_bootstrap_failure_stops_before_platform_setup(self):
        result = self.run_setup('--repository-commit', COMMIT, TEST_FAIL='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('continued ', result.stdout)

    def test_resume_uses_current_pin_without_recursing(self):
        checkout_scripts = self.home / 'home-platform/scripts'
        (self.home / 'home-platform/.git').mkdir()
        shutil.copy(self.script, checkout_scripts / 'setup-home-platform.sh')
        (checkout_scripts / 'setup-repository.sh').write_text('echo "helper $*"\n', encoding='utf8')
        (checkout_scripts / 'github-auth-git.py').touch()
        (checkout_scripts / 'k3s-encryption-check.sh').write_text('echo reached-cluster-check\nexit 42\n', encoding='utf8')
        self.script = checkout_scripts / 'setup-home-platform.sh'
        result = self.run_setup()
        self.assertEqual(result.returncode, 42, result.stderr)
        self.assertNotIn('helper --checkout', result.stdout)
        self.assertIn('reached-cluster-check', result.stdout)


if __name__ == '__main__':
    unittest.main()
