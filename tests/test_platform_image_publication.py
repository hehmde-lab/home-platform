"""Verify the platform publishes Atlas and the active helper images."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


SELECTOR = ROOT / ".github/scripts/changed-platform-images.py"
ZERO = "0" * 40
CONTEXTS = {
    "atlas": "./images/atlas",
    "backup": "./images/backup",
    "mc": "./images/mc",
    "kubectl": "./images/kubectl",
}


class ImageSelectionTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        for directory in CONTEXTS.values():
            self.write(directory + "/Dockerfile")
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def write(self, name):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture\n", encoding="utf-8")
        return path

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def select(self, before, after):
        result = subprocess.run(
            [sys.executable, str(SELECTOR), before, after],
            cwd=self.repo,
            capture_output=True,
            text=True,
            check=True,
        )
        entries = json.loads(result.stdout)
        self.assertEqual(len(entries), len({e["image"] for e in entries}))
        return {e["image"]: e["context"] for e in entries}

    def test_new_branch_and_single_directory(self):
        self.assertEqual(self.select(ZERO, self.base), CONTEXTS)
        for name, directory in CONTEXTS.items():
            with self.subTest(image=name):
                self.write(directory + "/src/one file")
                self.write(directory + "/src/another")
                current = self.commit()
                self.assertEqual(self.select(self.base, current), {name: directory})
                self.base = current

    def test_full_push_range_and_rename(self):
        source = self.write("images/mc/file")
        first = self.commit()
        source.rename(self.repo / "images/atlas/file")
        second = self.commit()
        self.assertEqual(
            self.select(first, second), {"mc": "./images/mc", "atlas": "./images/atlas"}
        )
        self.write("images/kubectl/extra")
        self.write("images/backup/export.py")
        self.assertEqual(self.select(first, self.commit()), CONTEXTS)

    def test_unrelated_changes_and_reverts(self):
        for path in (
            "atlas/main.go",
            "images/atlas-old/main.go",
            "images/mc2/Dockerfile",
            "images/README.md",
            "images/silo/Dockerfile",
            ".github/workflows/publish-platform-images.yml",
            "helm/home-platform/values.yaml",
        ):
            self.write(path)
        temporary = self.write("images/atlas/temp")
        self.commit()
        temporary.unlink()
        self.assertEqual(self.select(self.base, self.commit()), {})

    def test_deleted_file_and_branch(self):
        source = self.write("images/mc/obsolete")
        before = self.commit()
        source.unlink()
        after = self.commit()
        self.assertEqual(self.select(before, after), {"mc": "./images/mc"})
        self.assertEqual(self.select(after, ZERO), {})

    def test_unknown_base_fails_closed(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.select("a" * 40, self.base)


class PlatformImagePublicationTests(unittest.TestCase):
    def test_only_selected_images_can_publish(self):
        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/publish-platform-images.yml").read_text(
                encoding="utf8"
            )
        )
        # PyYAML reads the unquoted YAML 1.1 key "on" as True.
        self.assertEqual(workflow[True], {"push": {"branches": ["main"]}})
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        detect = workflow["jobs"]["detect"]
        self.assertEqual(detect["steps"][0]["with"]["fetch-depth"], 0)
        self.assertIn(SELECTOR.name, str(detect["steps"]))
        self.assertIn("github.event.before", str(detect["steps"]))
        publish = workflow["jobs"]["publish"]
        self.assertEqual(publish["needs"], "detect")
        self.assertIn("needs.detect.outputs.images != '[]'", publish["if"])
        self.assertEqual(
            publish["strategy"]["matrix"],
            {"include": "${{ fromJSON(needs.detect.outputs.images) }}"},
        )
        self.assertIn("matrix.image", publish["concurrency"]["group"])
        build = next(step for step in publish["steps"] if step.get("id") == "build")
        self.assertEqual(build["with"]["context"], "${{ matrix.context }}")
        self.assertEqual(build["with"]["platforms"], "linux/arm64")
        self.assertIn(
            "run-${{ github.run_id }}-${{ github.run_attempt }}", build["with"]["tags"]
        )
        scan = next(step for step in publish["steps"] if step.get("id") == "scan")
        self.assertEqual(
            scan["env"]["IMAGE_DIGEST"], "${{ steps.build.outputs.digest }}"
        )
        self.assertIn("scan-reports/image.txt", scan["run"])
        self.assertIn("trivy-${{ matrix.image }}", str(publish["steps"]))
        for context in CONTEXTS.values():
            self.assertTrue((ROOT / context / "Dockerfile").is_file())
        self.assertFalse((ROOT / "images/silo/Dockerfile").exists())

    def test_platform_keeps_pinned_public_silo(self):
        values = yaml.safe_load(
            (ROOT / "helm/home-platform/values.yaml").read_text(encoding="utf8")
        )
        image = values["silo"]["image"]
        self.assertEqual(image["repository"], "docker.io/pgsty/silo")
        self.assertEqual(
            image["tag"],
            "sha256:03a0c8c46c8d171499b7a7765aaea4e868b1efa6c2706b792f863ceffcf3a293",
        )


if __name__ == "__main__":
    unittest.main()
