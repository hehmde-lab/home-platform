"""Exercise initialization and reset gates using temporary paths and stubbed commands."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASH = r"C:\Program Files\Git\bin\bash.exe" if os.name == "nt" else shutil.which("bash")


class InitServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for directory in (
            "bin",
            "scripts",
            "etc-k3s",
            "data/postgres",
            "data/silo",
            "data/authentik-postgres",
        ):
            (self.root / directory).mkdir(parents=True, exist_ok=True)
        (self.root / "etc-k3s/k3s.yaml").touch()
        shutil.copy(ROOT / "scripts/k3s-encryption-check.sh", self.root / "scripts")
        self.stub("uname", "echo aarch64")
        self.stub("hostname", "echo test-node")
        self.stub("helm", "echo v4.3.2")
        self.stub("dpkg-query", 'printf "install ok installed"')
        self.stub("kubectl", 'echo kubectl >> "$TRACE"')
        self.stub("apt-get", 'echo apt >> "$TRACE"')
        self.stub("curl", "exit 0")
        self.stub(
            "findmnt", '[[ ${TEST_MOUNT:-} ]] && printf "%s\\n" "$TEST_MOUNT"; exit 0'
        )
        self.stub(
            "k3s",
            """if [[ $1 == --version ]]; then
          echo "k3s version ${TEST_VERSION:-v1.36.1+k3s1} (test)"
        elif [[ ${TEST_DISABLED:-} ]]; then
          echo 'Encryption Status: Disabled'
        else
          printf 'Encryption Status: Enabled\\n * secretbox key1\\n'
        fi""",
        )
        self.uninstaller = self.root / "uninstall"
        self.uninstaller.write_text(
            '#!/usr/bin/env bash\necho uninstall >> "$TRACE"\nexit 19\n',
            encoding="utf8",
        )
        self.uninstaller.chmod(0o755)
        script = (ROOT / "scripts/init-server.sh").read_text(encoding="utf8")
        script = script.replace("[[ $EUID -eq 0 ]]", "true").replace(
            "[[ -r /etc/os-release ]]", "true"
        )
        script = script.replace(". /etc/os-release", "ID=debian; VERSION_ID=13")
        # The fixture can test the requested mode without privileges to chown.
        owner_install = "install -d -m 0700 -o 999 -g 999"
        self.assertIn(owner_install, script)
        if os.name == "nt" or os.geteuid() != 0:
            command = "mkdir -p" if os.name == "nt" else "install -d -m 0700"
            script = script.replace(owner_install, command)
        for source, dest in [
            ("/usr/local/bin/k3s-uninstall.sh", self.uninstaller),
            ("/var/lib/platform", self.root / "data"),
            ("/root/home-platform-credentials", self.root / "credentials"),
            ("/etc/rancher/k3s", self.root / "etc-k3s"),
            ("/var/lib/rancher/k3s", self.root / "data-k3s"),
            ("/etc/systemd/system/k3s.service", self.root / "k3s.service"),
        ]:
            script = script.replace(source, dest.as_posix())
        self.script = self.root / "scripts/init-server.sh"
        self.script.write_text(script, encoding="utf8")

    def tearDown(self):
        self.tmp.cleanup()

    def stub(self, name, body):
        path = self.root / "bin" / name
        path.write_text("#!/usr/bin/env bash\n" + body + "\n", encoding="utf8")
        path.chmod(0o755)

    def run_init(self, *args, **extra):
        env = dict(
            os.environ,
            TRACE=(self.root / "trace").as_posix(),
            STUB_BIN=(self.root / "bin").as_posix(),
            **extra,
        )
        prefix = 'STUB_BIN=$(cygpath -u "$STUB_BIN"); ' if os.name == "nt" else ""
        return subprocess.run(
            [
                BASH,
                "-c",
                prefix + 'export PATH="$STUB_BIN:$PATH"; bash "$@"',
                "_",
                self.script.as_posix(),
                *args,
            ],
            capture_output=True,
            text=True,
            env=env,
        )

    def test_existing_compatible_cluster_is_reused_and_missing_directory_recreated(
        self,
    ):
        shutil.rmtree(self.root / "data/postgres")
        result = self.run_init()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.root / "data/postgres").is_dir())
        if os.name != "nt":
            self.assertEqual(
                (self.root / "data/postgres").stat().st_mode & 0o777, 0o700
            )
        self.assertEqual(
            (self.root / "trace").read_text().splitlines(), ["kubectl"] * 4
        )

    def test_incompatible_version_or_encryption_fail_before_changes(self):
        for changes in ({"TEST_VERSION": "v0.0.0"}, {"TEST_DISABLED": "1"}):
            with self.subTest(changes=changes):
                self.assertNotEqual(self.run_init(**changes).returncode, 0)
                self.assertFalse((self.root / "trace").exists())

    def test_waits_until_the_node_is_registered(self):
        self.stub("sleep", "exit 0")
        self.stub(
            "kubectl",
            """if [[ $1 == get ]]; then
          echo get >> "$TRACE"
          count=$(grep -c '^get$' "$TRACE")
          (( count >= 3 )) || exit 1
        fi""",
        )
        result = self.run_init()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(
            (self.root / "trace").read_text().splitlines().count("get"), 3
        )

    def test_partial_k3s_fails_without_install(self):
        (self.root / "bin/k3s").unlink()
        result = self.run_init()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("K3s data or configuration exists", result.stderr)

    def test_erase_rejects_mount_and_only_runs_uninstaller_when_explicit(self):
        result = self.run_init(
            "--erase", TEST_MOUNT=(self.root / "data/postgres").as_posix()
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing mounted storage", result.stderr)
        self.assertFalse((self.root / "trace").exists())
        result = self.run_init("--erase")
        self.assertEqual(result.returncode, 19, result.stderr)
        self.assertEqual((self.root / "trace").read_text().splitlines(), ["uninstall"])

    def test_erase_rejects_symlink(self):
        shutil.rmtree(self.root / "data/postgres")
        try:
            (self.root / "data/postgres").symlink_to(
                self.root, target_is_directory=True
            )
        except OSError:
            self.skipTest("Creating symlinks is unavailable")
        result = self.run_init("--erase")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing symlink", result.stderr)
        self.assertFalse((self.root / "trace").exists())

    def test_incomplete_uninstall_preserves_platform_data(self):
        self.uninstaller.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf8")
        marker = self.root / "data/postgres/preserved"
        marker.touch()
        result = self.run_init("--erase")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("K3s removal is incomplete", result.stderr)
        self.assertTrue(marker.exists())


if __name__ == "__main__":
    unittest.main()
