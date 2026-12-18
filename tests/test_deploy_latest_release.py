import runpy
import unittest
from pathlib import Path


HELPER = Path(__file__).resolve().parents[1] / "scripts/release/application-release.py"
checks = runpy.run_path(str(HELPER))
image_overrides = checks["image_overrides"]
selected_run = checks["selected_run"]
encoded_values_ref = checks["encoded_values_ref"]


class ReleaseValidationTest(unittest.TestCase):
    def test_values_ref_is_a_single_url_segment(self):
        self.assertEqual(encoded_values_ref("release/v1.0+rc"), "release%2Fv1.0%2Brc")
        self.assertEqual(encoded_values_ref("fix/#42%2F"), "fix%2F%2342%252F")
        for name in (
            "",
            "-",
            "@",
            "/foo",
            "foo/",
            "foo//bar",
            ".hidden",
            "foo/.bar",
            "foo.lock/bar",
            "trailing.",
            "a..b",
            "a@{1}",
            "a b",
            "a\nb",
            "a\x7fb",
            "a~",
            "a^1",
            "a:b",
            "a?b",
            "a*",
            "a[b",
            "a\\b",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                encoded_values_ref(name)

    def test_only_a_matching_successful_workflow_run_is_accepted(self):
        sha = "a" * 40
        run = {
            "id": 12,
            "head_sha": sha,
            "run_attempt": 2,
            "html_url": "sample",
            "head_branch": "main",
            "event": "workflow_dispatch",
            "status": "completed",
            "conclusion": "success",
        }
        self.assertEqual(selected_run(run, sha, "12"), f"12 {sha} 2 sample")
        for change in (
            {"id": 13},
            {"head_sha": "main"},
            {"head_sha": "b" * 40},
            {"head_branch": "feature"},
            {"event": "pull_request"},
            {"run_attempt": 0},
            {"status": "in_progress"},
            {"conclusion": "failure"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                selected_run(run | change, sha, "12")
        for runs in (None, [run, run]):
            with self.assertRaises(ValueError):
                checks["find_publication"]({"workflow_runs": runs}, sha)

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
