"""Exercise non-destructive initialization using temporary paths and stubbed commands."""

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
            "scripts/lib",
            "etc-k3s",
            "data/postgres",
            "data/silo",
            "data/authentik-postgres",
        ):
            (self.root / directory).mkdir(parents=True, exist_ok=True)
        (self.root / "etc-k3s/k3s.yaml").touch()
        shutil.copy(
            ROOT / "scripts/lib/k3s-encryption-check.sh", self.root / "scripts/lib"
        )
        self.stub("uname", "echo aarch64")
        self.stub("hostname", "echo test-node")
        self.stub("helm", "echo v4.3.2")
        self.stub("dpkg-query", 'printf "install ok installed"')
        self.stub(
            "kubectl",
            """echo "$*" >> "$TRACE"
            if [[ $1 == label ]]; then
              [[ -d $STUB_BIN/../data/postgres && -d $STUB_BIN/../data/silo ]] || exit 1
            fi
            if [[ -n ${TEST_RESOURCE:-} && " $* " == *" get $TEST_RESOURCE "* ]]; then
              [[ -z ${TEST_FAIL:-} ]] || exit 1
              echo "$TEST_RESOURCE"
            fi""",
        )
        self.stub("apt-get", 'echo "apt-get $*" >> "$TRACE"')
        self.stub("curl", "exit 0")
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
        script = (ROOT / "scripts/init-server.sh").read_text(encoding="utf8")
        script = script.replace("[[ $EUID -eq 0 ]]", "true").replace(
            "[[ -r /etc/os-release ]]", "true"
        )
        script = script.replace(". /etc/os-release", "ID=debian; VERSION_ID=13")
        script = script.replace("command -v k3s >/dev/null", '[[ -x "$STUB_BIN/k3s" ]]')
        # The fixture can test the requested mode without privileges to chown.
        owner_install = "install -d -m 0700 -o 999 -g 999"
        self.assertIn(owner_install, script)
        if os.name == "nt" or os.geteuid() != 0:
            command = "mkdir -p" if os.name == "nt" else "install -d -m 0700"
            script = script.replace(owner_install, command)
        for source, dest in [
            ("/etc/home-platform/backup", self.root / "backup"),
            ("/var/lib/platform", self.root / "data"),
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

    def test_fresh_install_prepares_both_directories_before_labelling(self):
        (self.root / "bin/k3s").rename(self.root / "bin/k3s-fixture")
        shutil.rmtree(self.root / "etc-k3s")
        shutil.rmtree(self.root / "data")
        self.stub("fstrim", "exit 1")
        self.stub("systemctl", "exit 1")
        self.stub("sh", 'mv "$STUB_BIN/k3s-fixture" "$STUB_BIN/k3s"')
        result = self.run_init()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        trace = (self.root / "trace").read_text().splitlines()
        installs = [
            line.split() for line in trace if line.startswith("apt-get install ")
        ]
        self.assertEqual(len(installs), 1)
        self.assertIn("gh", installs[0])
        self.assertEqual(
            trace[-1], "label node test-node home-platform/storage=true --overwrite"
        )
        for service in ("postgres", "silo"):
            self.assertTrue((self.root / "data" / service).is_dir())
            self.assertIn(
                f"get pv/platform-{service}-data --ignore-not-found -o name", trace
            )
            self.assertIn(
                f"-n platform get pvc/platform-{service}-data --ignore-not-found -o name",
                trace,
            )

    def test_existing_cluster_installs_only_missing_gh_once(self):
        self.stub(
            "dpkg-query",
            """if [[ ${!#} == gh && ! -e $STUB_BIN/gh-installed ]]; then exit 1; fi
            printf 'install ok installed'""",
        )
        self.stub(
            "apt-get",
            """echo "apt-get $*" >> "$TRACE"
            if [[ $1 == install ]]; then : > "$STUB_BIN/gh-installed"; fi""",
        )
        for _ in range(2):
            result = self.run_init()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        commands = [
            line
            for line in (self.root / "trace").read_text().splitlines()
            if line.startswith("apt-get ")
        ]
        self.assertEqual(commands, ["apt-get update", "apt-get install -y gh"])

    def test_existing_cluster_preserves_data_and_creates_unclaimed_directory(self):
        marker = self.root / "data/silo/preserved"
        marker.touch()
        (self.root / "data/postgres").rmdir()
        result = self.run_init()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(marker.exists())
        self.assertTrue((self.root / "data/postgres").is_dir())
        if os.name != "nt":
            self.assertEqual(
                (self.root / "data/postgres").stat().st_mode & 0o777, 0o700
            )
        trace = (self.root / "trace").read_text()
        self.assertNotIn("apt", trace)
        self.assertNotIn("platform-silo-data", trace)
        self.assertIn("label node", trace)

    def test_existing_storage_or_failed_lookup_blocks_missing_directory(self):
        postgres = self.root / "data/postgres"
        silo = self.root / "data/silo"
        postgres.rmdir()
        silo.rmdir()
        for service in ("postgres", "silo"):
            for kind in ("pv", "pvc"):
                for fail in ("", "1"):
                    resource = f"{kind}/platform-{service}-data"
                    with self.subTest(resource=resource, fail=fail):
                        trace = self.root / "trace"
                        trace.unlink(missing_ok=True)
                        result = self.run_init(TEST_RESOURCE=resource, TEST_FAIL=fail)
                        self.assertNotEqual(result.returncode, 0, result.stdout)
                        self.assertIn(resource, result.stderr)
                        self.assertFalse(postgres.exists())
                        self.assertFalse(silo.exists())
                        self.assertNotIn("label node", trace.read_text())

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

    def test_removed_erase_option_fails_without_changes(self):
        marker = self.root / "data/postgres/preserved"
        marker.touch()
        result = self.run_init("--erase")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(marker.exists())
        self.assertFalse((self.root / "trace").exists())

    def test_backup_enrollment_requires_opt_in_and_never_repeats_on_update(self):
        shutil.copytree(ROOT / "scripts/backup", self.root / "scripts/backup")
        self.stub("dpkg", "exit 0")
        self.stub(
            "python3",
            '[[ $1 == */backup/backup-volume.py ]] || exit 1; shift; echo "backup $*" >> "$TRACE"',
        )
        args = (
            "--backup-drive",
            "/dev/disk/by-id/usb-example",
            "--confirm-backup-wipe",
            "usb-example:1000000000",
        )
        for invalid in (args[:2], args[:3] + ("wrong:1000000000",)):
            self.assertNotEqual(self.run_init(*invalid).returncode, 0)
        self.assertFalse((self.root / "trace").exists())
        result = self.run_init(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.root / "backup").mkdir()
        self.assertNotEqual(self.run_init(*args).returncode, 0)
        result = self.run_init()
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [
            line
            for line in (self.root / "trace").read_text().splitlines()
            if line.startswith("backup ")
        ]
        self.assertEqual(
            commands, ["backup install " + " ".join(args), "backup install"]
        )

    def test_incomplete_backup_tree_fails_before_host_changes(self):
        shutil.copytree(ROOT / "scripts/backup", self.root / "scripts/backup")
        unit = "backup/systemd/home-platform-backup-attach.service"
        (self.root / "scripts" / unit).unlink()
        (self.root / "backup").mkdir()
        result = self.run_init()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing " + unit, result.stderr)
        self.assertFalse((self.root / "trace").exists())


if __name__ == "__main__":
    unittest.main()
