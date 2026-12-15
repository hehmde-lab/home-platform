import json
import base64
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/setup-application.sh"


class ReleaseValidationTest(unittest.TestCase):
    def test_declared_components_must_match_release(self):
        script = SCRIPT.read_text().split("<<'PY'\n")[2].split("\nPY\n", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            rendered = Path(directory) / "rendered.yaml"
            release = Path(directory) / "release.json"
            release.write_text(json.dumps({"components": {"web": {}}}))

            def check(components):
                encoded = base64.b64encode(json.dumps(components).encode()).decode()
                rendered.write_text(f'  components: "{encoded}"\n')
                return subprocess.run(
                    [sys.executable, "-c", script, str(rendered), str(release)],
                    capture_output=True,
                )

            self.assertEqual(check({"web": {}}).returncode, 0)
            self.assertNotEqual(check({"web": {}, "api": {}}).returncode, 0)

    def test_manifest_is_bound_to_run_and_images(self):
        script = SCRIPT.read_text().split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        sha = "a" * 40
        manifest = {
            "schemaVersion": 1,
            "source": {"repository": "lab/app", "sha": sha},
            "release": "run-12-1",
            "components": {
                "web": {
                    "repository": "ghcr.io/lab/app/web",
                    "digest": "sha256:" + "b" * 64,
                }
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "release.json"
            output = Path(directory) / "overrides.json"

            def check(value):
                source.write_text(json.dumps(value))
                return subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        script,
                        str(source),
                        str(output),
                        "lab/app",
                        sha,
                        "12",
                        "1",
                    ],
                    capture_output=True,
                )

            self.assertEqual(check(manifest).returncode, 0)
            self.assertEqual(
                json.loads(output.read_text())["components"]["web"]["image"][
                    "repository"
                ],
                "ghcr.io/lab/app/web",
            )
            manifest["source"]["sha"] = "c" * 40
            self.assertNotEqual(check(manifest).returncode, 0)
            manifest["source"]["sha"] = sha
            manifest["components"]["web"]["digest"] = "latest"
            self.assertNotEqual(check(manifest).returncode, 0)


if __name__ == "__main__":
    unittest.main()
