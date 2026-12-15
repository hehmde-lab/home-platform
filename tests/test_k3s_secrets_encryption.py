"""Local-only checks for the fresh-install encryption gate."""

import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INIT = (ROOT / "scripts/init-server.sh").read_text(encoding="utf-8")
SETUP = (ROOT / "scripts/setup-home-platform.sh").read_text(encoding="utf-8")
BASH = r"C:\Program Files\Git\bin\bash.exe" if os.name == "nt" else shutil.which("bash")


class EncryptionGateTests(unittest.TestCase):
    def check_status(self, status, exit_code=0):
        env = dict(os.environ, TEST_STATUS=status, TEST_EXIT=str(exit_code))
        return subprocess.run(
            [
                BASH,
                "-c",
                "source scripts/k3s-encryption-check.sh; "
                'k3s() { printf "%s\\n" "$TEST_STATUS"; return "$TEST_EXIT"; }; '
                "require_k3s_secretbox",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )

    def test_accepts_only_enabled_active_secretbox(self):
        self.assertEqual(
            self.check_status(
                "Encryption Status: Enabled\n * secretbox key1"
            ).returncode,
            0,
        )
        self.assertEqual(
            self.check_status(
                "Encryption Status: Enabled\n * XSalsa20-POLY1305 secretboxkey"
            ).returncode,
            0,
        )
        for status, code in [
            ("", 1),
            ("Encryption Status: Disabled\n * secretbox key1", 0),
            ("Encryption Status: Enabled\n   secretbox old\n * AES-CBC active", 0),
            ("Encryption Status: Enabled, but not verified\n * secretbox key1", 0),
        ]:
            self.assertNotEqual(self.check_status(status, code).returncode, 0, status)

    def test_encryption_gate_and_no_implicit_reset(self):
        self.assertLess(
            INIT.index("K3s data or configuration exists without K3s"),
            INIT.index(
                "apt-get update", INIT.index("else\n  if [[ -e /etc/rancher/k3s")
            ),
        )
        for marker in (
            "/etc/rancher/k3s",
            "/var/lib/rancher/k3s",
            "/etc/systemd/system/k3s.service",
            "${!K3S_@}",
            "${!INSTALL_K3S_@}",
        ):
            self.assertIn(marker, INIT)
        self.assertNotIn("--erase", INIT)
        self.assertNotIn("--erase", SETUP)
        self.assertIn(
            "--secrets-encryption --secrets-encryption-provider secretbox", INIT
        )
        self.assertLess(
            INIT.index("require_k3s_secretbox\n"), INIT.index("kubectl label node")
        )
        self.assertLess(
            SETUP.index("require_k3s_secretbox\n"),
            SETUP.index("kubectl create namespace"),
        )
        self.assertLess(
            SETUP.index("require_k3s_secretbox\n"), SETUP.index("prepare_credentials\n")
        )

    def test_shell_syntax(self):
        for name in (
            "init-server.sh",
            "setup-home-platform.sh",
            "platform-credentials.sh",
            "k3s-encryption-check.sh",
        ):
            subprocess.run([BASH, "-n", str(ROOT / "scripts" / name)], check=True)


if __name__ == "__main__":
    unittest.main()
