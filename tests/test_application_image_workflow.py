import os
import pathlib
import subprocess
import sys
import tempfile
import textwrap
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/publish-application-images.yml"


class ApplicationImageWorkflowTest(unittest.TestCase):
    def setUp(self):
        content = WORKFLOW.read_text(encoding="utf-8")
        start = content.index("          import json, os, pathlib, re, sys, yaml")
        end = content.index("          PY", start)
        self.script = textwrap.dedent(content[start:end])
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        (self.root / "backend").mkdir()
        (self.root / "backend/Dockerfile").write_text("FROM scratch\n")
        self.values = {"nameOverride": "example", "imageRepositoryRoot": "ghcr.io/hehmde-lab", "components": {"backend": {}}}

    def run_step(self):
        (self.root / "platform-values.yaml").write_text(yaml.safe_dump(self.values))
        env = dict(os.environ, VALUES_FILE="platform-values.yaml", REPOSITORY="hehmde-lab/example", GITHUB_OUTPUT=str(self.root / "output"))
        return subprocess.run([sys.executable, "-c", self.script], cwd=self.root, env=env, text=True, capture_output=True)

    def test_approved_repository_variable_diagnostics(self):
        content = WORKFLOW.read_text(encoding="utf-8")
        start = content.index("          import json, os, re, sys")
        end = content.index("          PY", start)
        script = textwrap.dedent(content[start:end])
        output = self.root / "selection"
        def select(value, project="gugum"):
            env = dict(os.environ, APPROVED_REPOSITORIES=value, PROJECT=project, GITHUB_OUTPUT=str(output))
            return subprocess.run([sys.executable, "-c", script], cwd=self.root, env=env, text=True, capture_output=True)
        for value in ("", "  "):
            result = select(value)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("APPLICATION_IMAGE_ALLOWED_REPOSITORIES Actions variable is missing or empty", result.stderr)
        result = select("not JSON")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("APPLICATION_IMAGE_ALLOWED_REPOSITORIES Actions variable must contain valid JSON", result.stderr)
        for value in ("{}", "[]", '{"gugum":"someone/untrusted"}', '{"other":"hehmde-lab/other"}'):
            self.assertNotEqual(select(value).returncode, 0)
        result = select('{"gugum":"hehmde-lab/gugum","other":"hehmde-lab/other"}')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(output.read_text().strip(), "repository=hehmde-lab/gugum")

    def test_derived_and_explicit_repositories(self):
        result = self.run_step()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ghcr.io/hehmde-lab/example/backend", (self.root / "output").read_text())
        self.values["imageRepositoryRoot"] = "invalid://root"
        self.values["components"]["backend"]["image"] = {"repository": "ghcr.io/hehmde-lab/example/backend"}
        result = self.run_step()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_repository_allowlist_remains_enforced(self):
        self.values["imageRepositoryRoot"] = "ghcr.io/other"
        result = self.run_step()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("image.repository must be", result.stderr)
        self.values["components"]["backend"]["image"] = {"repository": "ghcr.io/other/example/backend"}
        result = self.run_step()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("image.repository must be", result.stderr)


if __name__ == "__main__":
    unittest.main()
