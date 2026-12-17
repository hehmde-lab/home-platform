import json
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
        self.values = {
            "nameOverride": "example",
            "imageRepositoryRoot": "ghcr.io/hehmde-lab",
            "components": {"backend": {}},
        }

    def run_step(self):
        (self.root / "platform-values.yaml").write_text(yaml.safe_dump(self.values))
        env = dict(
            os.environ,
            VALUES_FILE="platform-values.yaml",
            REPOSITORY="hehmde-lab/example",
            GITHUB_OUTPUT=str(self.root / "output"),
        )
        return subprocess.run(
            [sys.executable, "-c", self.script],
            cwd=self.root,
            env=env,
            text=True,
            capture_output=True,
        )

    def test_caller_identity_is_organization_scoped_and_manual_main_only(self):
        content = WORKFLOW.read_text(encoding="utf-8")
        start = content.index("          import os, re, sys")
        end = content.index("          PY", start)
        script = textwrap.dedent(content[start:end])
        output = self.root / "selection"
        base = {
            "CALLER_REPOSITORY": "hehmde-lab/gugum",
            "CALLER_EVENT": "workflow_dispatch",
            "CALLER_REF": "refs/heads/main",
            "CALLER_SHA": "a" * 40,
        }

        def validate(**changes):
            output.unlink(missing_ok=True)
            env = dict(os.environ, **{**base, **changes}, GITHUB_OUTPUT=str(output))
            return subprocess.run(
                [sys.executable, "-c", script],
                cwd=self.root,
                env=env,
                text=True,
                capture_output=True,
            )

        result = validate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            output.read_text().splitlines(),
            ["repository=hehmde-lab/gugum", "sha=" + "a" * 40],
        )
        for change in (
            {"CALLER_REPOSITORY": "other/gugum"},
            {"CALLER_REPOSITORY": "hehmde-lab/gugum\nother/repo"},
            {"CALLER_REPOSITORY": "hehmde-lab/gugum/other"},
            {"CALLER_EVENT": "pull_request"},
            {"CALLER_REF": "refs/heads/feature"},
            {"CALLER_SHA": "not-a-sha"},
        ):
            self.assertNotEqual(validate(**change).returncode, 0, change)
            self.assertFalse(output.exists(), change)

    def test_reusable_workflow_pins_source_and_minimizes_checkout_credentials(self):
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        self.assertIn("workflow_call", workflow[True])
        prepare = workflow["jobs"]["prepare"]
        checkout = next(
            step
            for step in prepare["steps"]
            if step.get("uses", "").startswith("actions/checkout@")
        )
        self.assertEqual(checkout["with"]["ref"], "${{ steps.caller.outputs.sha }}")
        self.assertNotIn("repository", checkout["with"])
        self.assertNotIn("token", checkout["with"])
        self.assertFalse(checkout["with"]["persist-credentials"])
        build = workflow["jobs"]["build"]
        self.assertEqual(build["needs"], "prepare")
        checkout = next(
            step
            for step in build["steps"]
            if step.get("uses", "").startswith("actions/checkout@")
        )
        self.assertEqual(checkout["with"]["ref"], "${{ needs.prepare.outputs.sha }}")
        self.assertNotIn("repository", checkout["with"])
        self.assertNotIn("token", checkout["with"])
        self.assertFalse(checkout["with"]["persist-credentials"])
        self.assertNotIn(
            "APPLICATION_SOURCE_TOKEN", WORKFLOW.read_text(encoding="utf-8")
        )
        for job in workflow["jobs"].values():
            for step in job.get("steps", []):
                if "uses" in step:
                    self.assertRegex(step["uses"], r"@[0-9a-f]{40}$")

    def test_native_arm_build_reuses_intermediate_layers_within_the_week(self):
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        build = workflow["jobs"]["build"]
        self.assertEqual(build["runs-on"], "ubuntu-24.04-arm")
        steps = build["steps"]
        for step in steps:
            self.assertNotIn("docker/setup-qemu-action", step.get("uses", ""))
        options = next(step for step in steps if step.get("id") == "build")["with"]
        self.assertEqual(options["platforms"], "linux/arm64")
        self.assertTrue(options["pull"])
        scope = "scope=app-${{ github.repository_id }}-${{ matrix.name }}-${{ needs.prepare.outputs.cache_epoch }}"
        self.assertEqual(options["cache-from"], f"type=gha,{scope}")
        self.assertEqual(options["cache-to"], f"type=gha,mode=max,{scope}")

    def test_candidate_requires_numeric_non_root_user_before_promotion(self):
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        steps = workflow["jobs"]["build"]["steps"]
        names = [step.get("name") for step in steps]
        check = names.index("Verify application image user")
        self.assertLess(names.index("Build and push candidate"), check)
        self.assertLess(check, names.index("Record component digest"))
        step = steps[check]
        self.assertEqual(step["env"]["IMAGE"], "${{ matrix.image }}")
        self.assertEqual(step["env"]["DIGEST"], "${{ steps.build.outputs.digest }}")
        self.assertIn(
            'docker pull --platform linux/arm64 "$IMAGE@$DIGEST"', step["run"]
        )
        self.assertIn('docker image inspect "$IMAGE@$DIGEST" |', step["run"])
        script = step["run"].split("python -I -c '", 1)[1].rstrip().removesuffix("'")

        def verify(user, arch="arm64"):
            config = {"User": user} if user is not None else {}
            image = {"Os": "linux", "Architecture": arch, "Config": config}
            return subprocess.run(
                [sys.executable, "-I", "-c", script],
                input=json.dumps([image]),
                text=True,
                capture_output=True,
            )

        for user in ("101", "101:101", "10001:10001"):
            result = verify(user)
            self.assertEqual(result.returncode, 0, result.stderr)
        for user in (None, "", "root", "app", "0", "0:101", "-1", "0101", "101\n"):
            with self.subTest(user=user):
                self.assertIn("numeric non-root USER", verify(user).stderr)
        self.assertIn("linux/arm64", verify("101", "amd64").stderr)

    def test_default_repository_matches_caller_and_cannot_be_redirected(self):
        self.values = {"components": {"backend": {}}}
        result = self.run_step()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "ghcr.io/hehmde-lab/example/backend", (self.root / "output").read_text()
        )
        self.values["nameOverride"] = "different"
        self.assertIn("image.repository must be", self.run_step().stderr)

    def test_derived_and_explicit_repositories(self):
        result = self.run_step()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "ghcr.io/hehmde-lab/example/backend", (self.root / "output").read_text()
        )
        self.values["imageRepositoryRoot"] = "invalid://root"
        self.values["components"]["backend"]["image"] = {
            "repository": "ghcr.io/hehmde-lab/example/backend"
        }
        result = self.run_step()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_repository_allowlist_remains_enforced(self):
        self.values["imageRepositoryRoot"] = "ghcr.io/other"
        result = self.run_step()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("image.repository must be", result.stderr)
        self.values["components"]["backend"]["image"] = {
            "repository": "ghcr.io/other/example/backend"
        }
        result = self.run_step()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("image.repository must be", result.stderr)


if __name__ == "__main__":
    unittest.main()
