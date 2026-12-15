import runpy
import unittest
from pathlib import Path


HELPER = Path(__file__).resolve().parents[1] / "scripts/application-release.py"
checks = runpy.run_path(str(HELPER))
image_overrides = checks["image_overrides"]
selected_run = checks["selected_run"]


class ReleaseValidationTest(unittest.TestCase):
    def test_only_one_valid_workflow_run_is_accepted(self):
        run = {"databaseId": 12, "headSha": "a" * 40, "attempt": 1, "url": "sample"}
        self.assertEqual(selected_run([run]), f"12 {run['headSha']} 1 sample")
        for runs in (
            [],
            [run, run],
            [run | {"headSha": "main"}],
            [run | {"attempt": 0}],
        ):
            with self.assertRaises(ValueError):
                selected_run(runs)

    def test_manifest_is_bound_to_run_and_images(self):
        sha = "a" * 40
        image = {"repository": "ghcr.io/lab/app/web", "digest": "sha256:" + "b" * 64}
        manifest = {
            "schemaVersion": 1,
            "source": {"repository": "lab/app", "sha": sha},
            "release": "run-12-1",
            "components": {"web": image},
        }
        args = ("lab/app", sha, "12", "1")
        self.assertEqual(
            image_overrides(manifest, *args),
            {"components": {"web": {"image": image}}},
        )
        for change in (
            {"source": {"repository": "lab/app", "sha": "c" * 40}},
            {"release": "run-12-2"},
            {"components": {}},
            {"components": {"web": image | {"digest": "latest"}}},
            {"components": {"web": image | {"repository": "ghcr.io/lab/other/web"}}},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                image_overrides(manifest | change, *args)


if __name__ == "__main__":
    unittest.main()
