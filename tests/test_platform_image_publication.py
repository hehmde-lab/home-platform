"""Verify the platform publishes only the still-used helper images."""
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class PlatformImagePublicationTests(unittest.TestCase):
    def test_matrix_excludes_retired_silo_repackaging(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/publish-platform-images.yml').read_text(encoding='utf8'))
        images = workflow['jobs']['publish']['strategy']['matrix']['include']
        self.assertEqual({image['image'] for image in images}, {'mc', 'kubectl'})
        for image in images:
            self.assertTrue((ROOT / 'images' / image['image'] / 'Dockerfile').is_file())
        self.assertFalse((ROOT / 'images/silo/Dockerfile').exists())

    def test_platform_keeps_pinned_public_silo(self):
        values = yaml.safe_load((ROOT / 'helm/home-platform/values.yaml').read_text(encoding='utf8'))
        image = values['silo']['image']
        self.assertEqual(image['repository'], 'docker.io/pgsty/silo')
        self.assertEqual(image['tag'], 'sha256:03a0c8c46c8d171499b7a7765aaea4e868b1efa6c2706b792f863ceffcf3a293')


if __name__ == '__main__':
    unittest.main()
