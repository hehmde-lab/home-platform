"""Check independent private chart publication and fail-closed visibility gates."""
import importlib.util
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
BASH = r'C:\Program Files\Git\bin\bash.exe' if os.name == 'nt' else shutil.which('bash')
spec = importlib.util.spec_from_file_location('chart_privacy', ROOT / '.github/scripts/chart-package-privacy.py')
privacy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(privacy)


class ChartPublicationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('helm'), 'Helm is required')
    def test_real_helm_packages_record_version_and_source_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            for chart in ('home-platform', 'application'):
                subprocess.run(['helm', 'package', str(ROOT / 'helm' / chart), '--version', '0.42.2',
                                '--app-version', 'a' * 40, '--destination', directory],
                               check=True, capture_output=True, text=True)
                with tarfile.open(Path(directory) / f'{chart}-0.42.2.tgz', 'r:gz') as archive:
                    metadata = yaml.safe_load(archive.extractfile(f'{chart}/Chart.yaml').read())
                self.assertEqual(metadata['version'], '0.42.2')
                self.assertEqual(metadata['appVersion'], 'a' * 40)
                self.assertEqual(metadata['sources'][0], 'https://github.com/hehmde-lab/home-platform')

    def test_separate_main_workflows_watch_only_their_chart(self):
        for chart in ('home-platform', 'application'):
            filename = 'publish-platform-chart.yml' if chart == 'home-platform' else 'publish-application-chart.yml'
            workflow = yaml.safe_load((ROOT / '.github/workflows' / filename).read_text(encoding='utf8'))
            self.assertEqual(workflow[True]['push']['paths'], [f'helm/{chart}/**'])
            self.assertEqual(workflow[True]['push']['branches'], ['main'])
            self.assertIn('workflow_dispatch', workflow[True])
            self.assertEqual(workflow['permissions'], {'contents': 'read', 'packages': 'write'})
            steps = workflow['jobs']['publish']['steps']
            publish = next(step for step in steps if step.get('env', {}).get('CHART_NAME') == chart)
            self.assertEqual(publish['env']['GHCR_TOKEN'], '${{ secrets.GITHUB_TOKEN }}')
            self.assertEqual(publish['run'], 'bash .github/scripts/publish-chart.sh')
            chart_meta = yaml.safe_load((ROOT / 'helm' / chart / 'Chart.yaml').read_text(encoding='utf8'))
            self.assertEqual(chart_meta['sources'][0], 'https://github.com/hehmde-lab/home-platform')

    def test_privacy_gate_blocks_public_and_unknown_status(self):
        with patch.object(privacy, 'TOKEN', 'dummy'), patch.object(privacy, 'fetch',
                side_effect=[(200, {'token': 'anonymous'}), (200, {'tags': []})]):
            with self.assertRaisesRegex(RuntimeError, 'publicly readable'):
                privacy.check('application', 'before')
        with patch.object(privacy, 'TOKEN', 'dummy'), patch.object(privacy, 'fetch',
                side_effect=[(403, None), (403, None)]):
            with self.assertRaisesRegex(RuntimeError, 'HTTP 403'):
                privacy.check('application', 'before')
        with patch.object(privacy, 'TOKEN', 'dummy'), patch.object(privacy, 'fetch',
                side_effect=[(403, None), (200, {'name': 'home-platform/charts/application',
                                                'package_type': 'container', 'visibility': 'public'})]):
            with self.assertRaisesRegex(RuntimeError, 'not private'):
                privacy.check('application', 'before')

    def test_privacy_gate_accepts_only_expected_private_package(self):
        record = {'name': 'home-platform/charts/application', 'package_type': 'container', 'visibility': 'private'}
        with patch.object(privacy, 'TOKEN', 'dummy'), patch.object(privacy, 'fetch',
                side_effect=[(403, None), (200, record)]):
            privacy.check('application', 'after')
        with patch.object(privacy, 'TOKEN', 'dummy'), patch.object(privacy, 'fetch',
                side_effect=[(403, None), (200, {**record, 'name': 'unexpected'})]):
            with self.assertRaisesRegex(RuntimeError, 'unexpected package identity'):
                privacy.check('application', 'after')

    def run_publish(self, chart='application', **extra):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            trace = root / 'trace'
            for name, body in {'python3': 'printf "privacy %s\\n" "$*" >> "$TRACE"; [[ ! ${TEST_DENY:-} ]]',
                               'helm': 'printf "helm %s\\n" "$*" >> "$TRACE"; if [[ $1 == registry ]]; then read -r -N 10 token; [[ $token == test-token ]]; fi'}.items():
                path = bin_dir / name
                path.write_text('#!/usr/bin/env bash\n' + body + '\n', encoding='utf8')
                path.chmod(0o755)
            env = dict(os.environ, TEST_BIN=bin_dir.as_posix(), TEST_TEMP=root.as_posix(), TRACE=trace.as_posix(),
                       GITHUB_REPOSITORY='hehmde-lab/home-platform', GITHUB_REF='refs/heads/main',
                       GITHUB_RUN_NUMBER='42', GITHUB_RUN_ATTEMPT='2', GITHUB_SHA='a' * 40,
                       GITHUB_ACTOR='tester', GHCR_TOKEN='test-token', CHART_NAME=chart)
            env.update(extra)
            prefix = ('TEST_BIN=$(cygpath -u "$TEST_BIN"); TEST_TEMP=$(cygpath -u "$TEST_TEMP"); '
                      if os.name == 'nt' else '')
            command = prefix + 'export RUNNER_TEMP="$TEST_TEMP" PATH="$TEST_BIN:$PATH"; bash "$1"'
            result = subprocess.run([BASH, '-c', command, '_', (ROOT / '.github/scripts/publish-chart.sh').as_posix()],
                                    cwd=ROOT, env=env, capture_output=True, text=True)
            return result, trace.read_text() if trace.exists() else ''

    def test_publish_versions_both_charts_without_token_in_arguments(self):
        for chart in ('home-platform', 'application'):
            with self.subTest(chart=chart):
                result, trace = self.run_publish(chart)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f'helm package helm/{chart} --version 0.42.2 --app-version ' + 'a' * 40, trace)
                self.assertIn('privacy .github/scripts/chart-package-privacy.py ' + chart + ' before', trace)
                self.assertIn('privacy .github/scripts/chart-package-privacy.py ' + chart + ' after', trace)
                self.assertNotIn('test-token', trace + result.stdout + result.stderr)

    def test_refuses_non_main_and_failed_privacy_before_helm(self):
        result, trace = self.run_publish(GITHUB_REF='refs/heads/other')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(trace, '')
        result, trace = self.run_publish(TEST_DENY='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('helm ', trace)


if __name__ == '__main__':
    unittest.main()
