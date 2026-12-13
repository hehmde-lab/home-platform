"""Contract checks for manual application publication and image rendering.

Requires Python with PyYAML and Helm. Run with python -m unittest discover -s tests.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/publish-application-images.yml'


class ImageWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))
        steps = workflow['jobs']['prepare']['steps']
        command = next(step['run'] for step in steps if step.get('id') == 'components')
        cls.parser = command.split("python - <<'PY'\n", 1)[1].rsplit('\nPY', 1)[0]

    def test_manual_dispatch_uses_selected_source_for_build_and_release(self):
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))
        # PyYAML 1.1 treats the workflow key 'on' as a boolean.
        event = workflow[True]
        self.assertEqual(set(event), {'workflow_dispatch'})
        self.assertEqual(event['workflow_dispatch']['inputs']['project']['type'], 'string')
        prepare = workflow['jobs']['prepare']
        selector = next(s for s in prepare['steps'] if s.get('id') == 'project')
        self.assertEqual(selector['env']['APPROVED_REPOSITORIES'], '${{ vars.APPLICATION_IMAGE_ALLOWED_REPOSITORIES }}')
        self.assertNotIn('${{ inputs.project }}', selector['run'])
        checkout = next(s for s in workflow['jobs']['build']['steps'] if s.get('uses', '').startswith('actions/checkout@'))
        self.assertEqual(checkout['with']['repository'], '${{ needs.prepare.outputs.repository }}')
        self.assertEqual(checkout['with']['ref'], '${{ needs.prepare.outputs.sha }}')
        release = next(s for s in workflow['jobs']['release']['steps'] if s.get('name') == 'Assemble release manifest')
        self.assertEqual(release['env']['REPOSITORY'], '${{ needs.prepare.outputs.repository }}')
        self.assertEqual(release['env']['SHA'], '${{ needs.prepare.outputs.sha }}')
        publish = next(s for s in workflow['jobs']['release']['steps'] if s.get('name') == 'Publish release manifest and promote images')
        self.assertEqual(publish['env']['REPOSITORY'], '${{ needs.prepare.outputs.repository }}')
        self.assertIn('image="ghcr.io/${REPOSITORY,,}/release"', publish['run'])

    def test_registry_auth_uses_job_scoped_github_token(self):
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        for name in ('build', 'release'):
            job = workflow['jobs'][name]
            self.assertEqual(job['permissions']['packages'], 'write')
            login = next(step for step in job['steps']
                         if step.get('uses', '').startswith('docker/login-action@'))
            self.assertEqual(login['with']['registry'], 'ghcr.io')
            self.assertEqual(login['with']['username'], '${{ github.actor }}')
            self.assertEqual(login['with']['password'], '${{ secrets.GITHUB_TOKEN }}')
        self.assertNotIn('GHCR_PUSH_TOKEN', WORKFLOW.read_text(encoding='utf-8'))
        self.assertNotIn('GHCR_USERNAME', WORKFLOW.read_text(encoding='utf-8'))

    def test_build_cache_is_isolated_and_refreshes_weekly(self):
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))
        prepare = workflow['jobs']['prepare']
        epoch = next(step for step in prepare['steps'] if step.get('id') == 'cache-epoch')
        self.assertIn('date -u +%G-W%V', epoch['run'])
        build = next(step for step in workflow['jobs']['build']['steps']
                     if step.get('name') == 'Build and push candidate')['with']
        scope = 'app-${{ inputs.project }}-${{ matrix.name }}-${{ needs.prepare.outputs.cache_epoch }}'
        self.assertEqual(build['cache-from'], f'type=gha,scope={scope}')
        self.assertEqual(build['cache-to'], f'type=gha,mode=max,scope={scope}')
        self.assertTrue(build['pull'])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.output = self.root / 'output'

    def test_repository_allowlist_rejects_unknown_or_invalid_sources(self):
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))
        command = next(step['run'] for step in workflow['jobs']['prepare']['steps'] if step.get('id') == 'project')
        selector = command.split("python - <<'PY'\n", 1)[1].rsplit('\nPY', 1)[0]
        def run(project, approved):
            env = dict(os.environ, PROJECT=project, APPROVED_REPOSITORIES=approved, GITHUB_OUTPUT=str(self.output))
            return subprocess.run(['python', '-c', selector], env=env, capture_output=True, text=True)
        good = run('sample', '{"sample":"hehmde-lab/sample"}')
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(self.output.read_text().strip(), 'repository=hehmde-lab/sample')
        for project, approved in [('other', '{"sample":"hehmde-lab/sample"}'),
                                  ('sample', '{}'), ('sample', 'not-json'),
                                  ('sample', '{"sample":"other/sample"}'),
                                  ('sample', '{"sample":"hehmde-lab/sample\\nrepository=evil"}'),
                                  ('sample', '{"sample":"hehmde-lab/../bad"}')]:
            self.assertNotEqual(run(project, approved).returncode, 0)

    def make_dockerfile(self, path):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('FROM scratch\n', encoding='utf-8')

    def parse(self, components, values_file='platform-values.yaml'):
        (self.root / 'platform-values.yaml').write_text(json.dumps({'components': components}), encoding='utf-8')
        env = dict(os.environ, VALUES_FILE=values_file, REPOSITORY='example/app', GITHUB_OUTPUT=str(self.output))
        result = subprocess.run(['python', '-c', self.parser], cwd=self.root, env=env, capture_output=True, text=True)
        if result.returncode == 0:
            matrix = json.loads(self.output.read_text(encoding='utf-8').split('=', 1)[1])
            return result, matrix['include']
        return result, None

    def test_defaults_overrides_and_opt_out(self):
        self.make_dockerfile('backend/Dockerfile')
        self.make_dockerfile('custom/Workerfile')
        result, matrix = self.parse({
            'backend': {'image': {'repository': 'ghcr.io/example/app/backend'}},
            'worker': {'image': {'repository': 'ghcr.io/example/app/worker'},
                       'build': {'context': './custom', 'dockerfile': './custom/Workerfile'}},
            'redis': {'build': {'enabled': False}, 'image': {'repository': 'redis'}},
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([item['name'] for item in matrix], ['backend', 'worker'])
        self.assertEqual(Path(matrix[0]['context']), Path('backend'))
        self.assertEqual(Path(matrix[0]['dockerfile']), Path('backend/Dockerfile'))
        self.assertEqual(Path(matrix[1]['dockerfile']), Path('custom/Workerfile'))

    def test_invalid_paths_and_registry_fail(self):
        component = {'image': {'repository': 'ghcr.io/example/app/backend'}}
        self.assertNotEqual(self.parse({'backend': component})[0].returncode, 0)
        self.make_dockerfile('backend/Dockerfile')
        self.assertNotEqual(self.parse({'backend': component}, '../outside.yaml')[0].returncode, 0)
        component['build'] = {'context': '../outside'}
        self.assertNotEqual(self.parse({'backend': component})[0].returncode, 0)
        component.pop('build')
        component['image']['repository'] = 'ghcr.io/other/project/backend'
        self.assertNotEqual(self.parse({'backend': component})[0].returncode, 0)

    def test_chart_tag_digest_and_bad_digest(self):
        component = {'replicas': 1, 'image': {'repository': 'example/backend', 'tag': 'v1'},
                     'service': {'port': 80, 'targetPort': 8080}}
        def render():
            values = self.root / 'values.json'
            values.write_text(json.dumps({'components': {'backend': component}}), encoding='utf-8')
            return subprocess.run(['helm', 'template', 'test', str(ROOT / 'helm/application'), '-f', str(values)],
                                  capture_output=True, text=True)
        tagged = render()
        self.assertEqual(tagged.returncode, 0, tagged.stderr)
        self.assertIn('example/backend:v1', tagged.stdout)
        component['image']['digest'] = 'sha256:' + 'a' * 64
        digest = render()
        self.assertEqual(digest.returncode, 0, digest.stderr)
        self.assertIn('example/backend@sha256:' + 'a' * 64, digest.stdout)
        component['image']['digest'] = 'sha256:bad'
        self.assertNotEqual(render().returncode, 0)


if __name__ == '__main__':
    unittest.main()
