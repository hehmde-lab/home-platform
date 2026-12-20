"""Exercise private OCI chart setup with stubbed Helm and Kubernetes commands."""

import base64
import os
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_atlas_image_recovery import CONFLICT, IMAGE, claim, deployment

ROOT = Path(__file__).resolve().parents[1]
BASH = r"C:\Program Files\Git\bin\bash.exe" if os.name == "nt" else shutil.which("bash")
SHA = "a" * 40
ATLAS_LATEST = "ghcr.io/hehmde-lab/home-platform/atlas:latest"
ATLAS_IMAGE = "ghcr.io/hehmde-lab/home-platform/atlas@sha256:" + "b" * 64
BACKUP_LATEST = "ghcr.io/hehmde-lab/home-platform/backup:latest"
BACKUP_IMAGE = "ghcr.io/hehmde-lab/home-platform/backup@sha256:" + "c" * 64
OLD_BACKUP = "ghcr.io/hehmde-lab/home-platform/backup@sha256:" + "d" * 64


class SetupOciTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "bin").mkdir()
        for folder in ("lib", "release", "tailscale"):
            (self.root / "scripts" / folder).mkdir(parents=True)
        (self.root / "data/postgres").mkdir(parents=True)
        (self.root / "data/silo").mkdir(parents=True)
        (self.root / "data/authentik-postgres").mkdir(parents=True)
        self.kubeconfig = self.root / "kubeconfig"
        self.kubeconfig.touch()
        self.units = self.root / "units"
        self.units.mkdir()
        (self.root / "server-ca.crt").write_text("fixture")
        self.trace = self.root / "trace"
        self.auth = self.root / "auth"
        self.stub(
            "helm",
            """echo "helm $*" >> "$TRACE"
        case "$1 $2" in
          'version --short') echo v4.3.2 ;;
          'show values')
            echo 'backup:'
            if [[ ${TEST_PREVIOUS_BACKUP:-} && $* == *'--version 0.43.1'* ]]; then
              echo "  image: $TEST_PREVIOUS_BACKUP"
            else
              echo "  image: $TEST_BACKUP_IMAGE"
              if [[ $TEST_BACKUP_IMAGE == *:latest && ! ${TEST_NO_BACKUP_RESOLUTION:-} ]]; then echo '  resolvedImage: ""'; fi
            fi
            [[ ${TEST_NO_BACKUP:-} ]] || echo '  prepareGuard: false'
            echo '    registrationGuardUpgrade: false'
            echo 'atlas:'
            [[ ${TEST_NO_MANAGED_ATLAS:-} ]] || echo '  useManagedImage: false'
            [[ ${TEST_NO_ATLAS_DISCOVERY:-} ]] || echo '  discoverAllByDefault: false'
            [[ ${TEST_NO_ATLAS_RUNNER:-} ]] || echo '  manualRunsEnabled: false'
            if [[ ${TEST_OLD_DIGEST:-} && $* == *'--version 0.45.1'* ]]; then
              echo "  managedImage: $TEST_OLD_DIGEST"
            else
              echo "  managedImage: $TEST_ATLAS_IMAGE"
              if [[ $TEST_ATLAS_IMAGE == *:latest && ! ${TEST_NO_RESOLUTION:-} ]]; then
                echo '  resolvedImage: ""'
                echo '  resolvedIconImage: ""'
              fi
            fi
            [[ ${TEST_OLD_CHART:-} ]] || echo '    sharedGatewayProvider: false' ;;
          'show chart')
            [[ -f $AUTH_FILE ]] || exit 1
            if [[ ${TEST_PREVIOUS_BACKUP:-} && $* == *'--version 0.43.1'* ]]; then
              echo "appVersion: ${TEST_PREVIOUS_SOURCE:-dddddddddddddddddddddddddddddddddddddddd}"
              echo 'version: 0.43.1'
              exit 0
            fi
            if [[ ${TEST_OLD_DIGEST:-} && $* == *'--version 0.45.1'* ]]; then
              echo "appVersion: ${TEST_OLD_SOURCE:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}"
              echo 'version: 0.45.1'
              exit 0
            fi
            [[ ${TEST_NO_SHARED_API:-} ]] || echo '  home-platform.hehmde.dev/api-routing: shared-v1'
            echo 'appVersion: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
            if [[ ${TEST_BAD_CHART:-} ]]; then echo 'version: invalid'; else echo "version: ${TEST_TARGET_VERSION:-0.1.1}"; fi ;;
          'registry login')
            if env | grep -q test-token; then exit 10; fi
            read -r -N 10 password
            [[ $password == test-token && ! ${TEST_LOGIN_FAIL:-} ]] || exit 1
            printf '{}\\n' > "$HELM_REGISTRY_CONFIG"
            touch "$AUTH_FILE" ;;
          'list --namespace')
            [[ -z ${TEST_LIST_FAIL:-} ]] || exit 1
            if [[ ${TEST_RELEASE:-} ]]; then
              if [[ -f $AUTH_FILE.installed ]]; then echo "$TEST_UPGRADED"
              elif [[ -f $AUTH_FILE.inspected && ${TEST_CONCURRENT:-} ]]; then echo '[]'
              else echo "$TEST_RELEASE"; fi
              exit 0
            fi
            if [[ ${TEST_EXISTING:-} || ${TEST_UNMANAGED:-} || -f $AUTH_FILE.installed ]]; then
              status=deployed
              if [[ ${TEST_FAILED_RELEASE:-} ]]; then status=failed; fi
              echo '[{"name":"home-platform","status":"'"$status"'","chart":"home-platform-'"${TEST_INSTALLED_VERSION:-0.1.1}"'"}]'
            else echo '[]'; fi ;;
          'history home-platform') echo "${TEST_HISTORY:-[]}" ;;
          'get values')
            if [[ $* != *' --all '* ]]; then
              [[ -z ${TEST_OVERRIDE_FAILURE:-} ]] || exit 1
              echo "$TEST_OVERRIDES"
              exit 0
            fi
            if [[ $* == *'--revision 22'* ]]; then echo "${TEST_FAILED_VALUES:-$TEST_NEW_VALUES}"
            elif [[ ${TEST_UPGRADED:-} && -f $AUTH_FILE.installed ]]; then echo "$TEST_NEW_VALUES"
            elif [[ -f $AUTH_FILE.gateway ]]; then echo "$TEST_ACTIVE"
            elif [[ -f $AUTH_FILE.isolated ]]; then echo "$TEST_ISOLATED"
            else echo "$TEST_VALUES"; fi ;;
          'upgrade --install')
            [[ -z ${TEST_UPGRADE_FAIL:-} ]] || exit 1
            if [[ $* == *'authorization.tailscale.isolationManaged=true'* ]]; then touch "$AUTH_FILE.isolated"; fi
            if [[ $* == *'authorization.enabled=true'* ]]; then touch "$AUTH_FILE.gateway"; fi
            touch "$AUTH_FILE.installed" "$AUTH_FILE.operator"; [[ ${TEST_BOOTSTRAP_MISSING:-} ]] || touch "$AUTH_FILE.recon" ;;
        esac""",
        )
        self.stub(
            "kubectl",
            """echo "kubectl $*" >> "$TRACE"
        if env | grep -Eq 'fixture-registry-token|fixture-auth-token'; then exit 97; fi
        if [[ $* == *'get deployment platform-atlas '*'--show-managed-fields'* ]]; then
          touch "$AUTH_FILE.inspected"
          if [[ -f $AUTH_FILE.patched ]]; then echo "$TEST_PATCHED"; else echo "$TEST_LIVE"; fi
          exit 0
        fi
        if [[ $* == *'patch deployment platform-atlas '* ]]; then
          [[ -z ${TEST_PATCH_FAIL:-} ]] || exit 1
          touch "$AUTH_FILE.patched"
          echo deployment.apps/platform-atlas
          exit 0
        fi
        if [[ $* == '-n platform get deployment platform-atlas --ignore-not-found '* ]]; then
          [[ -z ${TEST_ATLAS_READ_ERROR:-} ]] || exit 1
          echo "${TEST_ATLAS_DEPLOYED:-}"
        fi
        if [[ $* == '-n platform get configmap/atlas-host-metrics '* && ${TEST_NO_PUBLISHER:-} ]]; then exit 1; fi
        if [[ $* == 'get validatingadmissionpolicy platform-protect-application-registration '* ]]; then echo "${TEST_GUARD:-multi}"; fi
        if [[ $* == 'get validatingadmissionpolicybinding home-platform-backup '* && ${TEST_BACKUP_GUARD:-} ]]; then echo home-platform-backup; fi
        if [[ $* == '-n platform get podtemplate home-platform-backup-export '* ]]; then echo "${TEST_INSTALLED_IMAGE:-$TEST_BACKUP_RESOLVED}"; fi
        if [[ $* == '-n platform get configmaps -o name' ]]; then
          [[ -z ${TEST_CONFIGMAP_ERROR:-} ]] || exit 1
          echo "${TEST_CONFIGMAPS:-}"
        fi
        if [[ $* == 'get ingress --all-namespaces --field-selector metadata.name=platform-tailscale-gateway -o name' && ${TEST_LIVE_INGRESS:-} ]]; then
          echo ingress.networking.k8s.io/platform-tailscale-gateway
        fi
        if [[ $* == *'get namespace platform'* ]]; then echo namespace/platform; fi
        if [[ $* == *'get secret ghcr-pull'* ]]; then
          if [[ ${TEST_BAD_PULL:-} ]]; then echo 'Opaque present'
          elif [[ ${TEST_EMPTY_PULL:-} ]]; then echo 'kubernetes.io/dockerconfigjson '
          elif [[ $* == *'-n platform'* && ${TEST_MISSING_PULL:-} && ! -f $AUTH_FILE.pull ]]; then :
          else echo 'kubernetes.io/dockerconfigjson present'; fi
        fi
        if [[ $* == *'get secret platform-authentik-reconciler'* && ! ( ${TEST_MISSING_RECON:-} && ! -f $AUTH_FILE.recon ) ]]; then
          if [[ ${TEST_BAD_RECON:-} || ( ${TEST_CHANGE_RECON:-} && -f $AUTH_FILE.gateway_checked ) ]]; then echo 'Opaque '; else echo 'Opaque present'; fi
        fi
        if [[ $* == 'create -f -' ]]; then
          payload=$(cat)
          if [[ ${TEST_SECRET_CREATE_FAIL:-} ]]; then echo 'fixture-auth-token fixture-registry-token' >&2; exit 1; fi
          printf '%s\\n' "$payload" >> "$PAYLOAD_FILE"
          if [[ $payload == *'"name": "ghcr-pull"'* ]]; then touch "$AUTH_FILE.pull"; fi
          if [[ $payload == *'"name": "platform-authentik-reconciler"'* ]]; then touch "$AUTH_FILE.recon"; fi
        fi
        if [[ $* == *'get configmap home-platform-fresh-install'* ]]; then
          [[ ${TEST_EXISTING:-} || -f $AUTH_FILE.installed ]] && echo configmap/home-platform-fresh-install
        fi
        if [[ ${TEST_KUBECTL_FAIL:-} && $* == *'get secret platform-postgres-admin'* ]]; then exit 1; fi
        if [[ ${TEST_BOUND:-} && ${*//\\// } == *"get $TEST_BOUND "* ]]; then echo "$TEST_BOUND"; fi
        if [[ ${TEST_EXISTING:-} || -f $AUTH_FILE.installed ]]; then
          if [[ ! ${TEST_MISSING_SILO:-} && $* == *'get pvc/platform-silo-data'* ]]; then echo pvc/platform-silo-data; fi
          if [[ $* == *'get pv platform-silo-data'* ]]; then echo pv/platform-silo-data; fi
          if [[ $* == *'get secret/platform-silo-admin'* ]]; then echo secret/platform-silo-admin; fi
        fi
        if [[ ${TEST_EXISTING:-} && $* == *'get secret platform-silo-admin'* ]]; then echo secret/platform-silo-admin; fi
        if [[ ${TEST_EXISTING:-} && $* == *'get secret operator-oauth'* ]]; then echo secret/operator-oauth; fi
        if [[ ${TEST_MYSQL:-} && $* == *'get pv platform-mysql-data'* ]]; then echo pv/platform-mysql-data; fi
        if [[ $* == *'get deployment operator'* && ( ! ${TEST_OPERATOR_MISSING:-} || -f $AUTH_FILE.operator ) ]]; then echo deployment/operator; fi
        exit 0""",
        )
        self.stub(
            "python3",
            '''if [[ $1 == -c || $1 == *platform-release.py ]]; then exec "$REAL_PYTHON" "$@"; fi
        if [[ $1 == *platform_image.py && $2 == backup ]]; then
          echo "resolve backup" >> "$TRACE"
          [[ -n $HELM_REGISTRY_CONFIG && ! ${TEST_BACKUP_RESOLVE_FAIL:-} ]] || exit 1
          echo "$TEST_BACKUP_RESOLVED"
          exit 0
        fi
        if [[ $1 == *platform_image.py && $2 == atlas ]]; then
          echo "resolve Atlas" >> "$TRACE"
          [[ -n $HELM_REGISTRY_CONFIG && ! ${TEST_RESOLVE_FAIL:-} ]] || exit 1
          echo "$TEST_RESOLVED"
          exit 0
        fi
        if [[ $1 == *backup-volume.py ]]; then echo "backup-volume $2" >> "$TRACE"; exit 0; fi
        if [[ $1 == *tailscale-domain.py ]]; then [[ ${TEST_DOMAIN_FAIL:-} ]] && exit 1; echo tail123.ts.net; exit 0; fi
        if [[ $1 == *tailscale-approve-gateway.py ]]; then
          echo "gateway approval $2" >> "$TRACE"
          [[ -z ${TEST_APPROVAL_FAIL:-} ]] || exit 1
          exit 0
        fi
        echo 'tailscale bootstrap' >> "$TRACE"''',
        )
        self.stub("openssl", "printf '0123456789abcdef0123456789abcdef\\n'")
        self.stub("k3s", "exit 0")
        self.stub("uname", 'echo "${TEST_ARCH:-aarch64}"')
        self.stub(
            "install",
            """if [[ $1 == -d ]]; then mkdir -p "${@: -1}"; exit; fi
            [[ $1 == -m && $2 == 0644 && ${@: -1} == "$TEST_ROOT/"* ]] || exit 1
            shift 2
            cp "$@"
            """,
        )
        self.stub(
            "systemctl",
            """echo "systemctl $*" >> "$TRACE"
            [[ $* != "${TEST_SYSTEMCTL_FAIL:-}" ]]""",
        )
        (self.root / "scripts/lib/k3s-encryption-check.sh").write_text(
            'require_k3s_secretbox() { [[ ! -f $AUTH_FILE.gateway ]] || touch "$AUTH_FILE.gateway_checked"; '
            "[[ -z ${TEST_CHANGE_ENCRYPTION:-} || ! -f $AUTH_FILE.gateway_checked ]]; }\n"
        )
        (self.root / "scripts/init-server.sh").write_text(
            'echo "init-server $*" >> "$TRACE"\n'
            "[[ -z ${TEST_INIT_FAIL:-} ]] || exit 1\n"
        )
        (self.root / "scripts/tailscale/tailscale-bootstrap.py").touch()
        (self.root / "scripts/tailscale/tailscale-domain.py").touch()
        (self.root / "scripts/tailscale/tailscale-approve-gateway.py").touch()
        (self.root / "scripts/release/platform_image.py").touch()
        shutil.copy(
            ROOT / "scripts/release/platform-release.py", self.root / "scripts/release"
        )
        self.script = self.root / "scripts/setup-home-platform.sh"
        for name in ("setup-home-platform.sh", "lib/platform-credentials.sh"):
            source = (ROOT / "scripts" / name).read_text(encoding="utf8")
            source = source.replace("[[ $EUID -eq 0 ]]", "true").replace(
                "[[ -t 0 ]]", "[[ -z ${TEST_NONINTERACTIVE:-} ]]"
            )
            for path, fixture in (
                ("/etc/rancher/k3s/k3s.yaml", self.kubeconfig),
                ("/etc/home-platform/backup/drive.json", self.root / "drive.json"),
                ("/root/.config", self.root / "config"),
                ("/root/home-platform-credentials", self.root / "credentials"),
                ("/var/lib/platform", self.root / "data"),
                (
                    "/var/lib/rancher/k3s/server/tls/server-ca.crt",
                    self.root / "server-ca.crt",
                ),
                ("/usr/local/lib/atlas-host-metrics", self.root / "collector"),
                ("/etc/systemd/system", self.units),
            ):
                source = source.replace(path, fixture.as_posix())
            (self.root / "scripts" / name).write_text(
                source, encoding="utf8", newline="\n"
            )

    def test_gateway_name_argument_and_explicit_stage(self):
        result, trace = self.run_setup(
            args=("--gateway-name", "new-gateway", "--prepare-isolation")
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("authorization.tailscale.isolationManaged=true", trace)
        self.assertIn("https://new-gateway.tail123.ts.net", result.stdout)
        self.assertNotIn("Gateway domain", result.stderr)
        result, trace = self.run_setup(args=("--gateway-name",))
        self.assertNotEqual(result.returncode, 0)

    def test_gateway_domain_prompt_accepts_short_name(self):
        self.auth.touch()
        result, trace = self.run_setup(
            HOME_PLATFORM_GATEWAY_NAME="", input_text="my-home\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Gateway domain", result.stderr)
        self.assertIn(
            "identity.authentik.baseUrl=https://my-home.tail123.ts.net", trace
        )

    def test_gateway_domain_prompt_rejects_malformed_input_before_install(self):
        self.auth.touch()
        for domain in ("", "-home", "home.example.org", "https://home.tail123.ts.net/"):
            with self.subTest(domain=domain):
                result, trace = self.run_setup(
                    HOME_PLATFORM_GATEWAY_NAME="", input_text=domain + "\n"
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("create configmap home-platform-fresh-install", trace)
                self.assertNotIn("helm upgrade", trace)

    def test_gateway_domain_must_match_operator_tailnet_before_identity(self):
        self.auth.touch()
        result, trace = self.run_setup(
            HOME_PLATFORM_GATEWAY_NAME="", input_text="home.other.ts.net\n"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tail123.ts.net", result.stderr)
        self.assertNotIn("identity.authentik.enabled=true", trace)
        self.assertNotIn("publishIngress=true", trace)

    def test_new_gateway_domain_requires_name_without_terminal(self):
        self.auth.touch()
        result, trace = self.run_setup(
            HOME_PLATFORM_GATEWAY_NAME="", TEST_NONINTERACTIVE="1", input_text=""
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--gateway-name", result.stderr)
        self.assertNotIn("helm upgrade", trace)

    def test_initializer_runs_before_platform_setup(self):
        result, trace = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(trace.startswith("init-server "))
        self.assertNotIn("backup.enabled", trace)
        self.assertNotIn("resolve backup", trace)

    def test_host_metrics_install_refresh_and_opt_out(self):
        self.auth.touch()
        source = self.root / "scripts/metrics"
        shutil.copytree(ROOT / "scripts/metrics", source)
        setting = "home-platform:platform:true"
        result, trace = self.run_setup(TEST_ATLAS_DEPLOYED=setting)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(trace.rindex("helm upgrade"), trace.index("systemctl"))
        self.assertIn("ATLAS_METRICS", trace)
        self.assertIn("serviceaccount/atlas-host-publisher", trace)
        self.assertIn(
            "systemctl daemon-reload\nsystemctl start atlas-host-metrics.service\n"
            "systemctl enable --now atlas-host-metrics.timer",
            trace,
        )
        for name in (
            "atlas-host-token.service",
            "atlas-host-metrics.service",
            "atlas-host-metrics.timer",
        ):
            self.assertEqual(
                (self.units / name).read_bytes(), (source / name).read_bytes()
            )
        collector = self.root / "collector/host_metrics.py"
        self.assertEqual(
            collector.read_bytes(), (source / "host_metrics.py").read_bytes()
        )
        collector.write_text("old")
        self.trace.unlink()
        result, trace = self.existing_gateway(TEST_ATLAS_DEPLOYED=setting)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            collector.read_bytes(), (source / "host_metrics.py").read_bytes()
        )
        self.assertNotIn("systemctl disable", trace)
        for deployed in ("home-platform:platform:", "home-platform:platform:false", ""):
            self.trace.unlink()
            result, trace = self.existing_gateway(TEST_ATLAS_DEPLOYED=deployed)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("systemctl disable --now atlas-host-metrics.timer", trace)
            self.assertIn(
                "systemctl stop atlas-host-metrics.service atlas-host-token.service",
                trace,
            )
            self.assertNotIn("systemctl start", trace)

    def test_host_metrics_failure_does_not_enable_or_stop_timer(self):
        shutil.copytree(ROOT / "scripts/metrics", self.root / "scripts/metrics")
        (self.units / "atlas-host-metrics.timer").touch()
        for options in (
            {"TEST_UPGRADE_FAIL": "1"},
            {"TEST_ATLAS_READ_ERROR": "1"},
            {"TEST_ATLAS_DEPLOYED": "other:platform:true"},
            {
                "TEST_ATLAS_DEPLOYED": "home-platform:platform:true",
                "TEST_NO_PUBLISHER": "1",
            },
            {
                "TEST_ATLAS_DEPLOYED": "home-platform:platform:true",
                "TEST_SYSTEMCTL_FAIL": "start atlas-host-metrics.service",
            },
        ):
            with self.subTest(options=options):
                self.trace.unlink(missing_ok=True)
                result, trace = self.existing_gateway(**options)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("systemctl enable", trace)
                self.assertNotIn("systemctl disable", trace)
                self.assertNotIn("systemctl stop", trace)
                if "TEST_SYSTEMCTL_FAIL" in options:
                    self.assertIn("publication failed", result.stderr)
                else:
                    self.assertNotIn("systemctl", trace)

    def test_enrollment_requires_chart_support_and_stages_backup_guard(self):
        self.auth.touch()
        (self.root / "drive.json").touch()
        result, trace = self.run_setup(TEST_NO_BACKUP="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("lacks backup support", result.stderr)
        self.assertNotIn("helm upgrade", trace)
        result, trace = self.run_setup(args=("--platform-only",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(
            trace.index("backup.enabled=true --set backup.prepareGuard=true"),
            trace.index("backup.enabled=true --set backup.prepareGuard=false"),
        )
        self.assertIn("get cronjob home-platform-backup", trace)
        self.assertEqual(trace.count("resolve backup"), 1)
        for line in trace.splitlines():
            if line.startswith("helm upgrade"):
                self.assertIn("--set-string backup.image=" + BACKUP_LATEST, line)
                self.assertIn("--set-string backup.resolvedImage=" + BACKUP_IMAGE, line)
        self.assertIn("get podtemplate", trace)
        self.assertNotIn("backup-volume install", trace)

    def test_incompatible_or_failed_upgrade_never_reports_backup_ready(self):
        (self.root / "drive.json").touch()
        for settings in (
            {"TEST_BACKUP_IMAGE": ""},
            {"TEST_BACKUP_IMAGE": ATLAS_LATEST},
            {"TEST_NO_BACKUP_RESOLUTION": "1"},
            {"TEST_BACKUP_RESOLVE_FAIL": "1"},
            {"TEST_BACKUP_RESOLVED": ATLAS_IMAGE},
            {"TEST_ARCH": "x86_64"},
            {"TEST_INSTALLED_IMAGE": ATLAS_IMAGE},
            {"TEST_UPGRADE_FAIL": "1"},
        ):
            with self.subTest(settings=settings):
                self.trace.unlink(missing_ok=True)
                result, trace = self.existing_gateway(enabled=True, **settings)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertTrue(trace.startswith("init-server "))
                self.assertNotIn("backup-volume install", trace)
                self.assertNotIn("Backup schedule installed", result.stdout)
                if not (
                    {"TEST_INSTALLED_IMAGE", "TEST_UPGRADE_FAIL"} & settings.keys()
                ):
                    self.assertNotIn("helm upgrade", trace)

    def test_enrolled_platform_only_rerun_preserves_existing_guard_and_gateway(self):
        (self.root / "drive.json").touch()
        result, trace = self.existing_gateway(
            enabled=True,
            published=True,
            args=("--platform-only",),
            TEST_BACKUP_GUARD="1",
            TEST_TARGET_VERSION="0.2.3",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        (upgrade,) = [
            line for line in trace.splitlines() if line.startswith("helm upgrade")
        ]
        self.assertIn("--version 0.2.3", upgrade)
        self.assertIn("--reset-then-reuse-values", upgrade)
        self.assertIn("backup.enabled=true --set backup.prepareGuard=false", upgrade)
        self.assertNotIn("authorization.", upgrade)

    def test_installed_backup_refreshes_without_reenrollment_and_respects_pins(self):
        self.auth.touch()
        for selected, expected in (
            (BACKUP_LATEST, BACKUP_IMAGE),
            (OLD_BACKUP, OLD_BACKUP),
        ):
            with self.subTest(selected=selected):
                self.trace.unlink(missing_ok=True)
                values = self.gateway_values(enabled=True, published=True)
                values["backup"] = {
                    "enabled": True,
                    "image": selected,
                    "resolvedImage": OLD_BACKUP,
                }
                result, trace = self.run_setup(
                    TEST_EXISTING="1",
                    TEST_VALUES=json.dumps(values),
                    TEST_OVERRIDES=json.dumps({"backup": values["backup"]}),
                    TEST_INSTALLED_IMAGE=expected,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("--set-string backup.image=" + selected, trace)
                self.assertNotIn("backup.enabled=", trace)
                self.assertIn("get podtemplate", trace)
                if selected == BACKUP_LATEST:
                    self.assertIn(
                        "--set-string backup.resolvedImage=" + expected, trace
                    )
                    self.assertEqual(trace.count("resolve backup"), 1)
                else:
                    self.assertNotIn("resolve backup", trace)
                    self.assertNotIn("backup.resolvedImage=", trace)

    def test_legacy_backup_chart_keeps_its_pinned_exporter(self):
        (self.root / "drive.json").touch()
        result, trace = self.existing_gateway(
            TEST_BACKUP_IMAGE=OLD_BACKUP, TEST_INSTALLED_IMAGE=OLD_BACKUP
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--set-string backup.image=" + OLD_BACKUP, trace)
        self.assertNotIn("resolve backup", trace)
        self.assertNotIn("backup.resolvedImage=", trace)

    def test_initializer_failure_stops_platform_setup(self):
        result, trace = self.run_setup(TEST_INIT_FAIL="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(trace.strip(), "init-server")

    def test_removed_erase_option_fails_before_initialization(self):
        result, trace = self.run_setup(args=("--erase",))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(trace, "")

    def test_full_run_without_terminal_shares_one_ghcr_version_and_refreshes_state(
        self,
    ):
        shutil.copytree(ROOT / "scripts/metrics", self.root / "scripts/metrics")
        result, trace = self.existing_gateway(
            isolated=False,
            full_setup=True,
            TEST_ATLAS_DEPLOYED="home-platform:platform:true",
            HOME_PLATFORM_GATEWAY_NAME="",
            input_text="",
            TEST_NONINTERACTIVE="1",
            TEST_ISOLATED=json.dumps(self.gateway_values()),
            TEST_ACTIVE=json.dumps(self.gateway_values(enabled=True)),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("VERIFIED", result.stdout + result.stderr)
        self.assertNotIn("Gateway domain", result.stderr)
        self.assertIn("--platform-only", result.stderr)
        self.assertIn("publish ingress to the tailnet", result.stderr)
        self.assertEqual(trace.count("init-server "), 1)
        self.assertEqual(trace.count("helm show chart "), 1)
        self.assertEqual(trace.count("helm show values "), 1)
        self.assertEqual(trace.count("resolve Atlas"), 1)
        self.assertEqual(
            trace.count(
                "helm get values home-platform --namespace platform --all -o json"
            ),
            4,
        )
        self.assertEqual(
            trace.count("helm get values home-platform --namespace platform -o json"), 4
        )
        upgrades = [
            line for line in trace.splitlines() if line.startswith("helm upgrade")
        ]
        self.assertEqual(len(upgrades), 4)
        for line in upgrades:
            self.assertIn("--set-string atlas.resolvedImage=" + ATLAS_IMAGE, line)
            self.assertIn("--set atlas.useManagedImage=true", line)
            self.assertIn("--set atlas.discoverAllByDefault=true", line)
            self.assertIn("--set atlas.manualRunsEnabled=true", line)
            self.assertNotIn("atlas.namespaces=", line)
            self.assertIn("--reset-then-reuse-values", line)
            self.assertNotIn("atlas.image=", line)
            self.assertNotIn("atlas.enabled=", line)
            self.assertNotIn("atlas.routing=", line)
            self.assertIn(
                "oci://ghcr.io/hehmde-lab/home-platform/charts/home-platform --version 0.1.1",
                line,
            )
        self.assertNotIn("authorization.", upgrades[0])
        self.assertIn("isolationManaged=true", upgrades[1])
        self.assertIn("authorization.enabled=true", upgrades[2])
        self.assertIn("identity.authentik.mobileAuth=true", upgrades[2])
        self.assertIn("rollout status deployment/platform-mobile-auth", trace)
        self.assertLess(
            trace.index("rollout status deployment/platform-mobile-auth"),
            trace.index("publishIngress=true"),
        )
        self.assertIn("publishIngress=true", upgrades[3])
        self.assertEqual(trace.count("gateway approval"), 1)
        self.assertEqual(trace.count("get deployment platform-atlas"), 1)
        self.assertEqual(trace.count("systemctl start atlas-host-metrics.service"), 1)
        self.assertLess(trace.rindex("helm upgrade"), trace.index("systemctl start"))

    def test_fresh_full_run_installs_operator_guard_and_slots_before_gateway(self):
        def values(**options):
            state = self.gateway_values(**options)
            state["identity"]["authentik"]["baseUrl"] = (
                "https://platform.tail123.ts.net"
            )
            return json.dumps(state)

        self.auth.touch()
        result, trace = self.run_setup(
            full_setup=True,
            HOME_PLATFORM_GATEWAY_NAME="",
            input_text="platform.tail123.ts.net\n",
            TEST_VALUES=values(isolated=False),
            TEST_ISOLATED=values(),
            TEST_ACTIVE=values(enabled=True),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.count("Gateway domain"), 1)
        self.assertIn(
            "identity.authentik.baseUrl=https://platform.tail123.ts.net ", trace
        )
        self.assertIn("authorization.domain=platform.tail123.ts.net ", trace)
        self.assertIn("authorization.tailscale.hostname=platform ", trace)
        self.assertEqual(trace.count("helm show chart "), 1)
        self.assertEqual(trace.count("create configmap home-platform-fresh-install"), 1)
        upgrades = [
            line for line in trace.splitlines() if line.startswith("helm upgrade")
        ]
        self.assertEqual(len(upgrades), 6)
        self.assertEqual(trace.count("resolve Atlas"), 1)
        for line in upgrades:
            self.assertIn("--set-string atlas.resolvedImage=" + ATLAS_IMAGE, line)
            self.assertIn("--set-string atlas.resolvedIconImage=" + ATLAS_IMAGE, line)
            self.assertIn(
                "oci://ghcr.io/hehmde-lab/home-platform/charts/home-platform --version 0.1.1",
                line,
            )
        self.assertNotIn("--reset-then-reuse-values", upgrades[0])
        self.assertTrue(
            all("--reset-then-reuse-values" in line for line in upgrades[1:])
        )
        self.assertIn("applicationRegistrationGuardEnabled=true", upgrades[1])
        self.assertIn("applicationRegistrationSlotEnabled=true", upgrades[2])
        for line in upgrades[:2]:
            self.assertNotIn("atlas.useManagedImage", line)
            self.assertNotIn("atlas.image=", line)
        for line in upgrades[2:]:
            self.assertIn("--set atlas.useManagedImage=true", line)
            self.assertIn("--set atlas.discoverAllByDefault=true", line)
            self.assertIn("--set atlas.manualRunsEnabled=true", line)
        self.assertIn("publishIngress=true", upgrades[-1])

    def test_full_setup_stops_if_isolation_was_not_applied(self):
        result, trace = self.existing_gateway(
            isolated=False,
            full_setup=True,
            input_text="",
            TEST_ISOLATED=json.dumps(self.gateway_values(isolated=False)),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--prepare-isolation", result.stderr)
        self.assertNotIn("authorization.enabled=true", trace)
        self.assertNotIn("publishIngress=true", trace)
        self.assertNotIn("gateway approval", trace)

    def test_full_setup_still_requires_missing_credentials(self):
        result, trace = self.run_setup(
            full_setup=True, input_text="", TEST_NONINTERACTIVE="1"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("terminal is required for GitHub Packages login", result.stderr)
        self.assertNotIn("helm upgrade", trace)

    def test_full_run_rechecks_security_before_publication(self):
        for change in ("TEST_CHANGE_RECON", "TEST_CHANGE_ENCRYPTION"):
            with self.subTest(change=change):
                self.trace.unlink(missing_ok=True)
                for suffix in ("gateway_checked", "gateway", "isolated"):
                    self.auth.with_suffix("." + suffix).unlink(missing_ok=True)
                result, trace = self.existing_gateway(
                    isolated=False,
                    full_setup=True,
                    input_text="",
                    TEST_ISOLATED=json.dumps(self.gateway_values()),
                    TEST_ACTIVE=json.dumps(self.gateway_values(enabled=True)),
                    **{change: "1"},
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("authorization.enabled=true", trace)
                self.assertNotIn("publishIngress=true", trace)
                self.assertNotIn("gateway approval", trace)

    def test_non_tailscale_gateway_skips_host_approval(self):
        self.auth.touch()
        values = self.gateway_values(enabled=True, isolated=False)
        values["identity"]["authentik"]["baseUrl"] = "https://platform.example.org"
        del values["authorization"]["tailscale"]["publishIngress"]
        result, trace = self.run_setup(
            TEST_EXISTING="1", TEST_VALUES=json.dumps(values)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("gateway approval", trace)

    def test_explicit_platform_only_keeps_gateway_closed(self):
        self.auth.touch()
        result, trace = self.run_setup(
            args=("--platform-only",), TEST_NONINTERACTIVE="1"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--set atlas.useManagedImage=true", trace)
        self.assertIn("--set atlas.discoverAllByDefault=true", trace)
        self.assertIn("cluster-wide", result.stderr)
        self.assertIn("Pods, ReplicaSets and PodMetrics", result.stderr)
        self.assertIn("platform/atlas-host-metrics", result.stderr)
        self.assertIn("atlas.metricsEnabled=false", result.stderr)
        self.assertNotIn("atlas.metricsEnabled=", trace)
        self.assertNotIn("authorization.", trace)
        self.assertNotIn("gateway approval", trace)

    def test_managed_manual_runs_respect_overrides_and_image_capabilities(self):
        other = "ghcr.io/hehmde-lab/home-platform/atlas@sha256:" + "c" * 64
        for atlas, default_on in [
            ({"manualRunsEnabled": False, "metricsEnabled": False}, False),
            ({"manualRunsEnabled": True}, False),
            ({"image": ATLAS_IMAGE}, True),
            ({"managedImage": ATLAS_IMAGE}, True),
            ({"image": other}, False),
            ({"managedImage": other}, False),
        ]:
            with self.subTest(atlas=atlas):
                self.trace.unlink(missing_ok=True)
                result, trace = self.existing_gateway(
                    TEST_OVERRIDES=json.dumps({"atlas": atlas}),
                    TEST_ATLAS_IMAGE=ATLAS_IMAGE,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("--reset-then-reuse-values", trace)
                self.assertNotIn("atlas.metricsEnabled=", trace)
                self.assertEqual(
                    "--set atlas.manualRunsEnabled=true" in trace, default_on
                )
                self.assertNotIn("atlas.manualRunsEnabled=false", trace)

    def test_latest_does_not_replace_pins_or_enable_disabled_atlas(self):
        for atlas in ({"image": IMAGE}, {"managedImage": IMAGE}, {"enabled": False}):
            with self.subTest(atlas=atlas):
                self.trace.unlink(missing_ok=True)
                result, trace = self.existing_gateway(
                    TEST_OVERRIDES=json.dumps({"atlas": atlas}), TEST_RESOLVE_FAIL="1"
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("resolve Atlas", trace)
                self.assertNotIn("atlas.resolvedImage=", trace)
                self.assertNotIn("atlas.resolvedIconImage=", trace)
                self.assertNotIn("atlas.image=", trace)

    def test_invalid_atlas_release_state_stops_before_upgrade(self):
        for options in [
            {"TEST_RESOLVE_FAIL": "1"},
            {"TEST_RESOLVED": "untrusted/atlas:latest"},
            {"TEST_NO_RESOLUTION": "1"},
            {"TEST_NO_ATLAS_RUNNER": "1"},
            {"TEST_ATLAS_IMAGE": "latest"},
            {"TEST_OVERRIDE_FAILURE": "1"},
            {"TEST_OVERRIDES": "broken"},
            {"TEST_OVERRIDES": '{"atlas":{"manualRunsEnabled":"false"}}'},
            {"TEST_OVERRIDES": '{"atlas":{"image":false}}'},
        ]:
            with self.subTest(options=options):
                self.trace.unlink(missing_ok=True)
                result, trace = self.existing_gateway(**options)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("helm upgrade", trace)

    def test_amd64_does_not_select_arm64_atlas(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_ARCH="x86_64", TEST_NO_MANAGED_ATLAS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("atlas.", trace)
        self.assertNotIn("resolve Atlas", trace)
        self.assertNotIn("get deployment platform-atlas", trace)
        self.assertNotIn("systemctl", trace)

    def test_chart_without_managed_atlas_stops_before_install(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_NO_MANAGED_ATLAS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Atlas", result.stderr)
        self.assertNotIn("helm upgrade", trace)

    def test_chart_without_atlas_discovery_stops_before_upgrade(self):
        self.auth.touch()
        result, trace = self.run_setup(
            TEST_EXISTING="1",
            TEST_INSTALLED_VERSION="0.32.1",
            TEST_TARGET_VERSION="0.32.1",
            TEST_NO_ATLAS_DISCOVERY="1",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Atlas", result.stderr)
        self.assertNotIn("helm upgrade", trace)

    def tearDown(self):
        self.tmp.cleanup()

    def stub(self, name, body):
        path = self.root / "bin" / name
        path.write_text("#!/usr/bin/env bash\n" + body + "\n", encoding="utf8")
        path.chmod(0o755)

    def run_setup(
        self, args=(), input_text="tester\ntest-token\n", full_setup=False, **extra
    ):
        env = dict(
            os.environ,
            TEST_ROOT=self.root.as_posix(),
            TEST_BIN=(self.root / "bin").as_posix(),
            TRACE=self.trace.as_posix(),
            AUTH_FILE=self.auth.as_posix(),
            PAYLOAD_FILE=(self.root / "payloads").as_posix(),
            REAL_PYTHON=sys.executable,
            **extra,
        )
        if (
            not full_setup
            and not args
            and not any(
                key.startswith("HOME_PLATFORM_") and key != "HOME_PLATFORM_GATEWAY_NAME"
                for key in extra
            )
        ):
            args = ("--platform-only",)
        env.setdefault("TEST_ATLAS_IMAGE", ATLAS_LATEST)
        env.setdefault("TEST_RESOLVED", ATLAS_IMAGE)
        env.setdefault("TEST_BACKUP_IMAGE", BACKUP_LATEST)
        env.setdefault("TEST_BACKUP_RESOLVED", BACKUP_IMAGE)
        env.setdefault("TEST_OVERRIDES", "{}")
        env.setdefault("HOME_PLATFORM_GATEWAY_NAME", "platform")
        env.setdefault(
            "TEST_VALUES",
            json.dumps(
                {
                    "identity": {
                        "authentik": {
                            "enabled": env.get("TEST_IDENTITY_ENABLED") == "true",
                            "baseUrl": env.get("TEST_IDENTITY_ORIGIN", ""),
                        }
                    },
                    "authorization": {
                        "enabled": env.get("TEST_GATEWAY_ENABLED") == "true"
                    },
                }
            ),
        )
        prefix = 'TEST_BIN=$(cygpath -u "$TEST_BIN"); ' if os.name == "nt" else ""
        result = subprocess.run(
            [
                BASH,
                "-c",
                prefix
                + 'export PATH="$TEST_BIN:$PATH"; script=$1; shift; bash "$script" "$@"',
                "_",
                self.script.as_posix(),
                *args,
            ],
            input=input_text.encode(),
            capture_output=True,
            env=env,
        )
        result.stdout = result.stdout.decode()
        result.stderr = result.stderr.decode()
        return result, self.trace.read_text() if self.trace.exists() else ""

    def test_missing_secrets_created_without_credentials_in_arguments_or_output(self):
        self.auth.touch()
        result, trace = self.run_setup(
            input_text="fixture-user\nfixture-registry-token\n",
            TEST_EXISTING="1",
            TEST_IDENTITY_ENABLED="true",
            TEST_IDENTITY_ORIGIN="https://platform.example.ts.net",
            TEST_MISSING_PULL="1",
            TEST_MISSING_RECON="1",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payloads = [
            json.loads(line)
            for line in (self.root / "payloads").read_text().splitlines()
        ]
        self.assertEqual([p["metadata"]["name"] for p in payloads], ["ghcr-pull"])
        self.assertEqual(payloads[0]["type"], "kubernetes.io/dockerconfigjson")
        self.assertIn(".dockerconfigjson", payloads[0]["stringData"])
        config = json.loads(payloads[0]["stringData"][".dockerconfigjson"])
        self.assertEqual(
            base64.b64decode(config["auths"]["ghcr.io"]["auth"]),
            b"fixture-user:fixture-registry-token",
        )
        self.assertTrue(all(p["metadata"]["namespace"] == "platform" for p in payloads))
        for secret in ("fixture-registry-token", "fixture-auth-token"):
            self.assertNotIn(secret, trace + result.stdout + result.stderr)

    def test_existing_malformed_secret_stops_before_upgrade(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_BAD_PULL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("wrong type or is missing", result.stderr)
        self.assertNotIn("helm upgrade", trace)

    def test_registry_validation_uses_byte_order_under_non_c_locale(self):
        self.auth.touch()
        result, trace = self.run_setup(
            input_text="heh-mde\ngithub_pat_Abc123\n",
            TEST_EXISTING="1",
            TEST_IDENTITY_ENABLED="true",
            TEST_IDENTITY_ORIGIN="https://platform.example.ts.net",
            TEST_MISSING_PULL="1",
            LC_ALL="en_GB.UTF-8",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads((self.root / "payloads").read_text().splitlines()[0])
        config = json.loads(payload["stringData"][".dockerconfigjson"])
        self.assertEqual(
            base64.b64decode(config["auths"]["ghcr.io"]["auth"]),
            b"heh-mde:github_pat_Abc123",
        )
        self.assertNotIn("github_pat_Abc123", trace + result.stdout + result.stderr)

    def test_missing_reconciler_is_provisioned_by_bootstrap_without_prompt(self):
        self.auth.touch()
        result, trace = self.run_setup(
            input_text="",
            TEST_EXISTING="1",
            TEST_IDENTITY_ENABLED="true",
            TEST_IDENTITY_ORIGIN="https://platform.example.ts.net",
            TEST_MISSING_RECON="1",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.root / "payloads").exists())
        self.assertIn("--set identity.authentik.bootstrap.automated=true", trace)
        self.assertNotIn("Scoped Authentik API token", result.stdout)

    def test_secret_creation_error_does_not_echo_server_payload(self):
        self.auth.touch()
        result, trace = self.run_setup(
            input_text="fixture-user\nfixture-registry-token\n",
            TEST_EXISTING="1",
            TEST_IDENTITY_ENABLED="true",
            TEST_IDENTITY_ORIGIN="https://platform.example.ts.net",
            TEST_MISSING_PULL="1",
            TEST_SECRET_CREATE_FAIL="1",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(
            "fixture-registry-token", trace + result.stdout + result.stderr
        )
        self.assertIn("Could not create image-pull Secret", result.stderr)

    def test_existing_empty_secret_stops_before_upgrade(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_EMPTY_PULL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("helm upgrade", trace)

    def test_existing_malformed_reconciler_secret_stops_before_upgrade(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_BAD_RECON="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("platform-authentik-reconciler", result.stderr)
        self.assertNotIn("helm upgrade", trace)

    def test_existing_secrets_are_reused_without_application_namespace_changes(self):
        self.auth.touch()
        result, trace = self.run_setup(
            TEST_EXISTING="1",
            TEST_IDENTITY_ENABLED="true",
            TEST_IDENTITY_ORIGIN="https://platform.example.ts.net",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("kubectl create -f -", trace)
        self.assertNotIn("fixture-app", trace)
        self.assertFalse((self.root / "payloads").exists())

    def test_missing_secrets_noninteractive_fail_before_mutation(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_MISSING_PULL="1", TEST_NONINTERACTIVE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("A terminal is required", result.stderr)
        self.assertNotIn("helm upgrade", trace)
        self.assertNotIn("kubectl create", trace)

    def test_removed_administrator_script_mode_fails_without_mutation(self):
        result, trace = self.run_setup(args=("--configure-platform-administrator",))
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("kubectl", trace)
        self.assertNotIn("helm", trace)

    def test_removed_authentik_modes_fail_without_mutation(self):
        for mode in ("--enable-authentik", "--show-authentik-bootstrap-password"):
            with self.subTest(mode=mode):
                result, trace = self.run_setup(args=(mode,))
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("kubectl", trace)
                self.assertNotIn("helm", trace)

    def test_fresh_setup_logs_in_and_installs_resolved_oci_chart(self):
        result, trace = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            "helm registry login ghcr.io --username tester --password-stdin", trace
        )
        self.assertIn(
            "helm upgrade --install home-platform oci://ghcr.io/hehmde-lab/home-platform/charts/home-platform --version 0.1.1",
            trace,
        )
        self.assertIn("tailscale bootstrap", trace)
        self.assertIn("--set identity.authentik.enabled=true", trace)
        self.assertIn("--set identity.authentik.bootstrap.automated=true", trace)
        self.assertIn(
            "--set-string identity.authentik.baseUrl=https://platform.tail123.ts.net",
            trace,
        )
        self.assertIn("--wait-for-jobs --timeout 25m", trace)
        self.assertNotIn("test-token", trace + result.stdout + result.stderr)
        self.assertTrue((self.root / "config/helm/registry/config.json").is_file())

    def test_generated_credentials_do_not_include_openssl_newline(self):
        result, _ = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for key in ("POSTGRES_PASSWORD", "MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"):
            self.assertEqual(
                (self.root / "credentials" / key).read_bytes(),
                b"0123456789abcdef0123456789abcdef",
            )

    def test_existing_release_upgrades_with_preserved_values_without_reconfiguring_tailscale(
        self,
    ):
        self.auth.touch()
        result, trace = self.run_setup(TEST_EXISTING="1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("helm registry login", trace)
        self.assertIn("helm upgrade --install home-platform", trace)
        self.assertIn("--reset-then-reuse-values", trace)
        self.assertIn("--set tailscaleOperator.enabled=true", trace)
        self.assertNotIn("tailscale bootstrap", trace)
        self.assertNotIn("create secret generic platform-silo-admin", trace)

    def test_existing_authentik_keeps_origin_and_enables_automatic_bootstrap(self):
        self.auth.touch()
        result, trace = self.run_setup(
            TEST_EXISTING="1",
            TEST_IDENTITY_ENABLED="true",
            TEST_IDENTITY_ORIGIN="https://platform.example.ts.net",
            HOME_PLATFORM_GATEWAY_NAME="",
            input_text="\n",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Gateway domain", result.stderr)
        self.assertIn("platform.example.ts.net", result.stderr)
        self.assertIn("--set identity.authentik.bootstrap.automated=true", trace)
        self.assertNotIn("--set-string identity.authentik.baseUrl=", trace)

    def test_existing_gateway_domain_rejects_rename_or_different_tailnet(self):
        for domain in ("renamed", "platform.other.ts.net"):
            with self.subTest(domain=domain):
                result, trace = self.existing_gateway(
                    HOME_PLATFORM_GATEWAY_NAME="", input_text=domain + "\n"
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("helm upgrade", trace)

    def test_existing_gateway_domain_accepts_exact_hostname(self):
        result, trace = self.existing_gateway(
            HOME_PLATFORM_GATEWAY_NAME="", input_text="platform.example.ts.net\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--set-string identity.authentik.baseUrl=", trace)

    def test_missing_tailnet_domain_refuses_identity_upgrade(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_EXISTING="1", TEST_DOMAIN_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("helm upgrade", trace)

    def test_fresh_setup_prepares_operator_before_identity(self):
        self.auth.touch()
        result, trace = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        upgrades = [
            line for line in trace.splitlines() if line.startswith("helm upgrade")
        ]
        self.assertEqual(len(upgrades), 3)
        self.assertNotIn("identity.authentik.enabled", upgrades[0])
        self.assertIn("identity.authentik.enabled=true", upgrades[1])

        self.assertIn("applicationRegistrationGuardEnabled=true", upgrades[1])
        self.assertNotIn("applicationRegistrationSlotEnabled=true", upgrades[1])
        self.assertIn("applicationRegistrationSlotEnabled=true", upgrades[2])
        self.assertIn("identity.authentik.sharedGatewayProvider=true", upgrades[2])
        self.assertNotIn("authorization.enabled=true", trace)
        self.assertNotIn("reconciler.enabled=true", trace)

    def test_existing_release_prepares_missing_operator_before_identity(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_EXISTING="1", TEST_OPERATOR_MISSING="1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        upgrades = [
            line for line in trace.splitlines() if line.startswith("helm upgrade")
        ]
        self.assertEqual(len(upgrades), 3)
        self.assertIn("--reset-then-reuse-values", upgrades[0])
        self.assertNotIn("identity.authentik.enabled", upgrades[0])
        self.assertIn("identity.authentik.enabled=true", upgrades[1])

    def gateway_values(
        self, isolated=True, enabled=False, shared=True, published=False
    ):
        values = {
            "identity": {
                "authentik": {
                    "enabled": True,
                    "baseUrl": "https://platform.example.ts.net",
                    "applicationRegistrationSlotEnabled": True,
                    "reconciler": {"enabled": enabled},
                }
            },
            "authorization": {
                "enabled": enabled,
                "applicationOwnedGateway": enabled,
                "tailscale": {
                    "isolationManaged": isolated,
                    "enabled": isolated,
                    "httpsIngress": isolated,
                    "publishIngress": published,
                },
            },
        }
        if shared:
            values["identity"]["authentik"]["sharedGatewayProvider"] = True
        return values

    def existing_gateway(
        self, isolated=True, enabled=False, shared=True, published=False, **options
    ):
        self.auth.touch()
        values = self.gateway_values(isolated, enabled, shared, published)
        return self.run_setup(
            TEST_EXISTING="1", TEST_VALUES=json.dumps(values), **options
        )

    def test_upgrade_empty_slots_stages_shared_provider_without_attestation(self):
        result, trace = self.existing_gateway(shared=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("identity.authentik.sharedGatewayProvider=true", trace)
        self.assertNotIn("authorization.enabled=true", trace)

    def test_provider_migration_needs_explicit_confirmation(self):
        result, trace = self.existing_gateway(enabled=True, shared=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--shared-provider-migration-ready", result.stderr)
        self.assertNotIn("helm upgrade", trace)

    def test_provider_migration_requires_unpublished_gateway(self):
        for options in (
            {"published": True},
            {"TEST_LIVE_INGRESS": "1"},
            {"HOME_PLATFORM_PUBLISH_INGRESS": "true"},
        ):
            with self.subTest(options=options):
                result, trace = self.existing_gateway(
                    enabled=True,
                    shared=False,
                    HOME_PLATFORM_SHARED_PROVIDER_MIGRATION_READY="true",
                    **options,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("helm upgrade", trace)

    def test_provider_migration_refuses_remaining_or_unreadable_slots(self):
        for options in (
            {"TEST_CONFIGMAPS": "configmap/platform-application-registration"},
            {
                "TEST_CONFIGMAPS": "configmap/other\nconfigmap/platform-application-registration-12"
            },
            {"TEST_CONFIGMAP_ERROR": "1"},
        ):
            with self.subTest(options=options):
                result, trace = self.existing_gateway(
                    shared=False,
                    HOME_PLATFORM_SHARED_PROVIDER_MIGRATION_READY="true",
                    **options,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("helm upgrade", trace)

    def test_shared_gateway_repeat_preserves_current_registrations(self):
        result, trace = self.existing_gateway(
            enabled=True,
            published=True,
            TEST_CONFIGMAPS="configmap/platform-application-registration-1",
            TEST_LIVE_INGRESS="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("identity.authentik.sharedGatewayProvider=true", trace)
        self.assertNotIn("publishIngress=", trace)

    def test_upgrade_old_guard_keeps_slot_mounted(self):
        result, trace = self.existing_gateway(
            enabled=True,
            shared=False,
            TEST_GUARD="fixed-registration-slot",
            HOME_PLATFORM_SHARED_PROVIDER_MIGRATION_READY="true",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        upgrades = [
            line for line in trace.splitlines() if line.startswith("helm upgrade")
        ]
        self.assertEqual(len(upgrades), 2)
        self.assertIn("registrationGuardUpgrade=true", upgrades[0])
        self.assertIn("registrationGuardUpgrade=false", upgrades[1])
        self.assertNotIn("applicationRegistrationSlotEnabled=false", trace)
        self.assertNotIn("publishIngress=", trace)

    def test_existing_gateway_repeat_keeps_settings(self):
        result, trace = self.existing_gateway(enabled=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(trace.count("helm upgrade"), 1)
        self.assertNotIn("registrationGuardUpgrade=true", trace)
        self.assertNotIn("authorization.", trace)

    def test_published_gateway_rerun_checks_host_approval(self):
        result, trace = self.existing_gateway(enabled=True, published=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("gateway approval https://platform.example.ts.net", trace)

    def test_unpublished_gateway_never_checks_host_approval(self):
        result, trace = self.existing_gateway(enabled=True, published=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("gateway approval", trace)

    def test_isolation_preparation_leaves_gateway_closed(self):
        result, trace = self.run_setup(HOME_PLATFORM_PREPARE_ISOLATION="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("authorization.tailscale.isolationManaged=true", trace)
        self.assertIn("authorization.tailscale.publishIngress=false", trace)
        self.assertNotIn("authorization.enabled=true", trace)

    def test_gateway_requires_prior_isolation_even_if_preparing(self):
        result, trace = self.existing_gateway(
            isolated=False,
            HOME_PLATFORM_PREPARE_ISOLATION="true",
            HOME_PLATFORM_GATEWAY_READY="true",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("helm upgrade", trace)

    def test_gateway_acknowledgment_keeps_ingress_closed(self):
        result, trace = self.existing_gateway(HOME_PLATFORM_GATEWAY_READY="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("authorization.tailscale.publishIngress=false", trace)
        self.assertIn("authorization.enabled=true", trace)
        self.assertIn("authorization.authHost=platform.example.ts.net", trace)
        self.assertIn("identity.authentik.reconciler.enabled=true", trace)

    def test_publish_requires_existing_gateway(self):
        result, trace = self.existing_gateway(
            HOME_PLATFORM_GATEWAY_READY="true", HOME_PLATFORM_PUBLISH_INGRESS="true"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("helm upgrade", trace)

    def test_publish_after_gateway(self):
        result, trace = self.existing_gateway(
            enabled=True, HOME_PLATFORM_PUBLISH_INGRESS="true"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("authorization.tailscale.publishIngress=true", trace)
        self.assertIn("gateway approval https://platform.example.ts.net", trace)

    def test_gateway_approval_failure_stops_setup_and_can_retry(self):
        result, trace = self.existing_gateway(
            enabled=True,
            HOME_PLATFORM_PUBLISH_INGRESS="true",
            TEST_APPROVAL_FAIL="true",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("gateway approval https://platform.example.ts.net", trace)
        result, trace = self.existing_gateway(
            enabled=True, HOME_PLATFORM_PUBLISH_INGRESS="true"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("gateway approval https://platform.example.ts.net", trace)

    def test_chart_without_shared_api_cannot_publish(self):
        result, trace = self.run_setup(TEST_NO_SHARED_API="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("helm upgrade", trace)

    def test_old_chart_fails_before_install(self):
        result, trace = self.run_setup(TEST_OLD_CHART="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("helm upgrade", trace)

    def test_existing_authentik_rejects_changing_origin(self):
        self.auth.touch()
        result, trace = self.run_setup(
            TEST_EXISTING="1",
            TEST_IDENTITY_ENABLED="true",
            TEST_IDENTITY_ORIGIN="https://other.example.ts.net",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Changing an existing authentik origin", result.stderr)
        self.assertNotIn("helm upgrade", trace)

    def test_authentik_initialization_refuses_enabled_gateway(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_EXISTING="1", TEST_GATEWAY_ENABLED="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "Disable and review the existing authorization gateway", result.stderr
        )
        self.assertNotIn("helm upgrade", trace)

    def test_invalid_origin_fails_before_creating_credentials_or_upgrading(self):
        self.auth.touch()
        result, trace = self.run_setup(HOME_PLATFORM_GATEWAY_NAME="bad.example/path")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Gateway name must be", result.stderr)
        self.assertNotIn("create secret generic", trace)
        self.assertNotIn("helm upgrade", trace)

    def test_existing_release_refuses_mysql_volume(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_EXISTING="1", TEST_MYSQL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Legacy MySQL volume", result.stderr)
        self.assertNotIn("helm upgrade", trace)

    def test_existing_release_refuses_downgrade(self):
        self.auth.touch()
        for version in ("0.2.1", "0.1.2"):
            with self.subTest(version=version):
                self.trace.unlink(missing_ok=True)
                result, trace = self.run_setup(
                    TEST_EXISTING="1", TEST_INSTALLED_VERSION=version
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("refusing downgrade", result.stderr)
                self.assertNotIn("helm upgrade", trace)

    def test_existing_zero_patch_upgrades_without_reinitializing_identity(self):
        self.auth.touch()
        result, trace = self.run_setup(
            TEST_EXISTING="1",
            TEST_INSTALLED_VERSION="0.1.0",
            TEST_IDENTITY_ENABLED="true",
            TEST_IDENTITY_ORIGIN="https://platform.example.ts.net",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("helm upgrade --install home-platform", trace)
        self.assertIn("--reset-then-reuse-values", trace)
        self.assertIn("--set identity.authentik.bootstrap.automated=true", trace)
        self.assertNotIn("kubectl create -f -", trace)

    def test_refuses_downgrade_with_large_version_components(self):
        self.auth.touch()
        result, trace = self.run_setup(
            TEST_EXISTING="1", TEST_INSTALLED_VERSION="0.999999999999999999999.0"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing downgrade", result.stderr)
        self.assertNotIn("helm upgrade", trace)

    def test_large_target_version_compares_numerically(self):
        self.auth.touch()
        result, trace = self.run_setup(
            TEST_EXISTING="1",
            TEST_INSTALLED_VERSION="0.999999999999999999999.99",
            TEST_TARGET_VERSION="0.1000000000000000000000.1",
            TEST_IDENTITY_ENABLED="true",
            TEST_IDENTITY_ORIGIN="https://platform.example.ts.net",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("helm upgrade --install home-platform", trace)

    def test_rejects_noncanonical_installed_and_nonworkflow_target_versions(self):
        for options in (
            {"TEST_INSTALLED_VERSION": "0.01.0"},
            {"TEST_TARGET_VERSION": "0.1.0"},
        ):
            with self.subTest(options=options):
                self.auth.touch()
                result, trace = self.run_setup(TEST_EXISTING="1", **options)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("helm upgrade", trace)

    def test_unmanaged_or_unreadable_release_never_creates_marker(self):
        self.auth.touch()
        for failure in ("TEST_LIST_FAIL", "TEST_UNMANAGED"):
            with self.subTest(failure=failure):
                result, trace = self.run_setup(**{failure: "1"})
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("kubectl create", trace)
                self.assertNotIn("helm upgrade", trace)

    def test_malformed_release_flags_stop_before_helm_upgrade(self):
        values = self.gateway_values(enabled=True)
        values["authorization"]["tailscale"]["publishIngress"] = "false"
        self.auth.touch()
        result, trace = self.run_setup(
            TEST_EXISTING="1", TEST_VALUES=json.dumps(values)
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Expected a boolean", result.stderr)
        self.assertNotIn("helm upgrade", trace)

    def test_full_run_stops_when_identity_changes_between_stages(self):
        changed = self.gateway_values()
        changed["identity"]["authentik"]["baseUrl"] = "https://platform.changed.ts.net"
        result, trace = self.existing_gateway(
            isolated=False,
            full_setup=True,
            input_text="",
            TEST_ISOLATED=json.dumps(changed),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("identity changed", result.stderr)
        self.assertNotIn("authorization.enabled=true", trace)

    def atlas_transition(self, failed=True, **options):
        self.auth.touch()
        previous = {
            "revision": 21,
            "chart": "home-platform-0.43.1",
            "app_version": "d" * 40,
            "status": "deployed",
        }
        conflict = {
            "revision": 22,
            "chart": "home-platform-0.45.1",
            "app_version": SHA,
            "status": "failed",
            "description": CONFLICT,
        }

        def listing(entry):
            release = dict(entry, name="home-platform", namespace="platform")
            release["revision"] = str(entry["revision"])
            release.pop("description", None)
            return json.dumps([release])

        def values(image):
            data = self.gateway_values(enabled=True, published=True)
            data["atlas"] = {
                "enabled": True,
                "useManagedImage": True,
                "managedImage": image,
                "image": "",
            }
            return json.dumps(data)

        target = options.get("TEST_TARGET_VERSION", "0.45.1")
        upgraded = dict(
            conflict, chart="home-platform-" + target, status="deployed", revision=23
        )
        current = json.loads(values(options.get("TEST_ATLAS_IMAGE", ATLAS_IMAGE)))
        if current["atlas"]["managedImage"] == ATLAS_LATEST:
            current["atlas"]["resolvedImage"] = ATLAS_IMAGE
        previous_values = json.loads(values(IMAGE))
        if options.get("TEST_PREVIOUS_BACKUP"):
            previous_values["backup"] = {"enabled": True, "image": OLD_BACKUP}
        defaults = {
            "TEST_EXISTING": "1",
            "TEST_TARGET_VERSION": target,
            "TEST_ATLAS_IMAGE": ATLAS_IMAGE,
            "TEST_RELEASE": listing(conflict if failed else previous),
            "TEST_HISTORY": json.dumps([previous, conflict]),
            "TEST_UPGRADED": listing(upgraded),
            "TEST_VALUES": json.dumps(previous_values),
            "TEST_FAILED_VALUES": values(ATLAS_IMAGE),
            "TEST_NEW_VALUES": json.dumps(current),
            "TEST_OVERRIDES": '{"atlas":{"useManagedImage":true}}',
            "TEST_LIVE": json.dumps(deployment(claim("Apply"), claim("Update"))),
            "TEST_PATCHED": json.dumps(deployment(claim("Apply"))),
        }
        return self.run_setup(full_setup=True, **(defaults | options))

    def test_full_setup_recovers_atlas_then_reruns_without_patching(self):
        shutil.copytree(ROOT / "scripts/metrics", self.root / "scripts/metrics")
        result, trace = self.atlas_transition(
            TEST_ATLAS_DEPLOYED="home-platform:platform:true"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        patch = "patch deployment platform-atlas"
        self.assertEqual(trace.count(patch), 1)
        self.assertLess(trace.index("--revision 21"), trace.index(patch))
        self.assertLess(trace.index("--revision 22"), trace.index(patch))
        self.assertLess(trace.index(patch), trace.index("helm upgrade"))
        self.assertIn("systemctl enable --now atlas-host-metrics.timer", trace)
        self.assertNotIn("--force", trace)
        self.assertNotIn("helm rollback", trace)
        self.trace.unlink()
        result, trace = self.atlas_transition(
            TEST_ATLAS_DEPLOYED="home-platform:platform:true"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(patch, trace)

    def test_recover_pinned_chart_after_latest_chart_is_published(self):
        options = {
            "TEST_TARGET_VERSION": "0.46.1",
            "TEST_ATLAS_IMAGE": ATLAS_LATEST,
            "TEST_OLD_DIGEST": ATLAS_IMAGE,
        }
        for mismatch in ({"TEST_OLD_SOURCE": "f" * 40}, {"TEST_OLD_DIGEST": IMAGE}):
            with self.subTest(mismatch=mismatch):
                self.trace.unlink(missing_ok=True)
                result, trace = self.atlas_transition(**(options | mismatch))
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("patch deployment", trace)
                self.assertNotIn("helm upgrade", trace)
        self.trace.unlink()
        result, trace = self.atlas_transition(**options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--version 0.45.1", trace)
        self.assertEqual(trace.count("resolve Atlas"), 1)
        self.assertEqual(trace.count("patch deployment platform-atlas"), 1)
        self.assertIn("--set-string atlas.resolvedImage=" + ATLAS_IMAGE, trace)

    def test_backup_migration_uses_deployed_chart_during_atlas_recovery(self):
        overrides = {
            "atlas": {"useManagedImage": True},
            "backup": {"image": OLD_BACKUP},
        }
        options = {
            "TEST_TARGET_VERSION": "0.46.1",
            "TEST_ATLAS_IMAGE": ATLAS_LATEST,
            "TEST_OLD_DIGEST": ATLAS_IMAGE,
            "TEST_PREVIOUS_BACKUP": OLD_BACKUP,
            "TEST_OVERRIDES": json.dumps(overrides),
        }
        result, trace = self.atlas_transition(**options, TEST_PREVIOUS_SOURCE="a" * 40)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("helm upgrade", trace)
        self.assertNotIn("patch deployment", trace)
        self.trace.unlink()
        result, trace = self.atlas_transition(**options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--version 0.43.1", trace)
        self.assertEqual(trace.count("resolve backup"), 1)
        self.assertEqual(trace.count("resolve Atlas"), 1)
        self.assertLess(trace.index("resolve backup"), trace.index("patch deployment"))
        for line in trace.splitlines():
            if line.startswith("helm upgrade"):
                self.assertIn("--set-string backup.image=" + BACKUP_LATEST, line)
                self.assertIn("--set-string backup.resolvedImage=" + BACKUP_IMAGE, line)

    def test_legacy_backup_nondefault_pin_is_preserved(self):
        result, trace = self.atlas_transition(
            failed=False,
            TEST_PREVIOUS_BACKUP=BACKUP_IMAGE,
            TEST_OVERRIDES=json.dumps({"backup": {"image": OLD_BACKUP}}),
            TEST_INSTALLED_IMAGE=OLD_BACKUP,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--set-string backup.image=" + OLD_BACKUP, trace)
        self.assertNotIn("resolve backup", trace)
        self.assertNotIn("backup.resolvedImage=", trace)

    def test_rerun_refreshes_resolved_image_even_with_same_chart(self):
        previous = {
            "useManagedImage": True,
            "resolvedImage": IMAGE,
        }
        values = self.gateway_values(enabled=True, published=True)
        values["atlas"] = dict(previous, managedImage=ATLAS_LATEST, enabled=True)
        result, trace = self.run_setup(
            TEST_EXISTING="1",
            TEST_VALUES=json.dumps(values),
            TEST_OVERRIDES=json.dumps({"atlas": previous}),
            TEST_LIVE=json.dumps(deployment(claim("Apply"))),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--set-string atlas.resolvedImage=" + ATLAS_IMAGE, trace)
        self.assertNotIn(IMAGE, trace)
        self.assertNotIn("patch deployment", trace)

    def test_deployed_atlas_transition_repairs_before_upgrade(self):
        result, trace = self.atlas_transition(failed=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(trace.index("patch deployment"), trace.index("helm upgrade"))
        self.assertNotIn("helm history", trace)

    def test_unsafe_atlas_recovery_cannot_reach_upgrade(self):
        for options in (
            {"TEST_CONCURRENT": "1"},
            {
                "TEST_LIVE": json.dumps(
                    deployment(claim("Apply"), claim("Update", "other"))
                )
            },
            {"TEST_OVERRIDES": json.dumps({"atlas": {"image": IMAGE}})},
            {"TEST_FAILED_VALUES": "{}"},
            {"TEST_PATCH_FAIL": "1"},
            {"TEST_PATCHED": json.dumps(deployment(claim("Apply"), claim("Update")))},
        ):
            with self.subTest(options=options):
                self.trace.unlink(missing_ok=True)
                self.root.joinpath("auth.inspected").unlink(missing_ok=True)
                self.root.joinpath("auth.patched").unlink(missing_ok=True)
                result, trace = self.atlas_transition(**options)
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("helm upgrade", trace)
                if not {"TEST_PATCH_FAIL", "TEST_PATCHED"}.intersection(options):
                    self.assertNotIn("patch deployment", trace)

    def test_existing_release_refuses_failed_status(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_EXISTING="1", TEST_FAILED_RELEASE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not deployed", result.stderr)
        self.assertNotIn("helm upgrade", trace)

    def test_existing_release_refuses_missing_silo_state(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_EXISTING="1", TEST_MISSING_SILO="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("recover Silo", result.stderr)
        self.assertNotIn("helm upgrade", trace)

    def test_secret_inspection_failure_stops_setup(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_KUBECTL_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("create secret generic platform-postgres-admin", trace)
        self.assertNotIn("helm upgrade", trace)

    def use_host_initializer(self):
        """Exercise both scripts on a simulated existing Debian host."""
        self.stub("uname", "echo aarch64")
        self.stub("hostname", "echo test-node")
        self.stub("dpkg-query", "echo 'install ok installed'")
        self.stub("k3s", "echo 'k3s version v1.36.1+k3s1 (fixture)'")
        for name in ("curl", "apt-get", "systemctl", "fstrim"):
            self.stub(name, "exit 1")
        source = (ROOT / "scripts/init-server.sh").read_text(encoding="utf8")
        source = source.replace("[[ $EUID -eq 0 ]]", "true")
        source = source.replace("[[ -r /etc/os-release ]]", "true")
        source = source.replace(". /etc/os-release", "ID=debian; VERSION_ID=13")
        source = source.replace("/etc/rancher/k3s/k3s.yaml", self.kubeconfig.as_posix())
        source = source.replace(
            "/etc/home-platform/backup", (self.root / "backup").as_posix()
        )
        source = source.replace("/var/lib/platform", (self.root / "data").as_posix())
        (self.root / "scripts/init-server.sh").write_text(source, newline="\n")

    def test_missing_directory_with_existing_volume_refuses_initialization(self):
        self.use_host_initializer()
        self.auth.touch()
        for store in ("postgres", "silo"):
            path = self.root / "data" / store
            path.rmdir()
            for kind in ("pv", "pvc"):
                with self.subTest(store=store, kind=kind):
                    result, trace = self.run_setup(
                        TEST_BOUND=f"{kind} platform-{store}-data"
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(path.exists())
                    self.assertNotIn("helm upgrade", trace)
                    self.assertNotIn("kubectl create", trace)
            path.mkdir(exist_ok=True)

    def test_existing_data_without_credentials_refuses_regeneration(self):
        self.auth.touch()
        (self.root / "data/postgres/PG_VERSION").write_text("17")
        result, trace = self.run_setup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("restore credentials first", result.stderr)
        self.assertFalse((self.root / "credentials/POSTGRES_PASSWORD").exists())
        self.assertNotIn("tailscale bootstrap", trace)
        self.assertNotIn("helm upgrade", trace)

    def test_missing_data_directory_is_created_for_fresh_postgres(self):
        self.use_host_initializer()
        self.auth.touch()
        (self.root / "data/postgres").rmdir()
        result, trace = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.root / "data/postgres").is_dir())
        self.assertTrue((self.root / "credentials/POSTGRES_PASSWORD").exists())

    def test_failed_login_stops_before_creating_platform_state(self):
        result, trace = self.run_setup(TEST_LOGIN_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("kubectl create", trace)
        self.assertNotIn("helm upgrade", trace)
        self.assertNotIn("test-token", trace + result.stdout + result.stderr)

    def test_invalid_chart_version_stops_before_creating_platform_state(self):
        self.auth.touch()
        result, trace = self.run_setup(TEST_BAD_CHART="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid workflow version", result.stderr)
        self.assertNotIn("kubectl create", trace)
        self.assertNotIn("helm upgrade", trace)


if __name__ == "__main__":
    unittest.main()
