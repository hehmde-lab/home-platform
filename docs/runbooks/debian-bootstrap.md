# Set up a Debian server

Start here for a fresh single-node installation. Copy the complete
[scripts directory](../../scripts)
from a trusted Home Platform checkout, including all subdirectories.
When updating an older copy, replace the scripts directory as a unit so
the entry points and their helpers come from the same revision.
Run the commands **on the server**
from the directory containing `scripts/`. The setup script prepares the host and
installs the shared services and, by default, publishes the private gateway.

## 1. Check the host and access

- Use Debian 13 with sudo, working cgroups, synchronized time and a stable
  private address. Ensure `hostname -f` resolves to the server. Restrict SSH
  and the Kubernetes API (TCP 6443) to trusted administrators. Allow outbound
  DNS and HTTPS for Debian, K3s, Helm, image registries and Tailscale.
- The initializer accepts AMD64 and ARM64. **Check image compatibility before
  installing.** The current Authentik pin and application image workflow target
  ARM64. AMD64 host support alone does not establish that these workloads run.
- Confirm the data filesystem is persistent and mounted on boot. The
  [platform chart](../platform-chart.md) declares 50 GiB for PostgreSQL and
  1500 GiB for Silo. Directory capacities share free space on one filesystem.
  Allow room for logs, images, upgrades and recovery beyond application quotas.
- For optional removable backups, follow [disk enrollment](backup-restore.md#enroll-a-removable-disk) before invoking managed setup. Ordinary initialization never formats a disk. Copy the entire scripts directory, including the service units.

```bash
cat /etc/os-release
uname -m
hostname -f
free -h
lsblk -f
findmnt -T /var/lib
df -h /var/lib
df -i /var/lib
```

Review the [published chart and images](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/ci-cd.md) before setup. Have
these credentials available for hidden prompts in a private terminal.

| Purpose | What to prepare |
| --- | --- |
| Helm registry access | GitHub username and classic token with `read:packages`, access to the private chart and the [managed images](../images.md#publish-changed-images) used by setup, and any required SSO approval. Helm stores the login base64-encoded in root's protected registry config. |
| Platform image pulls | Separate GHCR login with read access to the required images. Setup creates `platform/ghcr-pull` if missing. |
| First Tailscale setup | Short-lived API token allowed to manage tag ownership, DNS, HTTPS and OAuth clients. Review the [tailnet changes](tailscale-access.md) first. |

## 2. Install the platform

Run [platform setup](../../scripts/setup-home-platform.sh) once for the full
installation, without stage flags, feature opt-ins or opt-outs. It calls the
host initializer and installs the managed services and host units itself.
**This isolates Traefik and publishes the gateway to the tailnet without
stopping for confirmation.** Review [private access](tailscale-access.md)
first because this can interrupt LAN access.

```bash
sudo bash scripts/setup-home-platform.sh
```

Check host readiness after setup.

```bash
sudo k3s secrets-encrypt status
sudo k3s kubectl get nodes -l home-platform/storage=true -o wide
sudo helm version --short
sudo gh --version
```

At **Gateway domain**, enter an unused lowercase name such as `home` or the
full hostname such as `home.tail123.ts.net`, without `https://` or a path.
Setup discovers your tailnet's DNS suffix from the operator and checks that
any full hostname uses it. On reruns, press Enter to keep the displayed domain.
Changing an existing Authentik address requires a separate migration.

To skip the prompt, pass a short name with `--gateway-name home` or set
`HOME_PLATFORM_GATEWAY_NAME` in the setup process. Without a terminal, setup
requires a name for a new gateway and reuses an existing domain automatically.
Missing credentials still require a private terminal.

For maintenance or a deliberate pause to test isolation, MFA or recovery
before publication, use the [individual stages](tailscale-access.md#managed-setup).
To preserve the current gateway stage, run
`sudo bash scripts/setup-home-platform.sh --platform-only` instead. This mode
preserves an already published gateway and checks its managed proxy approval.

A fresh run upgrades Debian packages, prepares `/var/lib/platform/postgres`
and `/var/lib/platform/silo`, and enables periodic TRIM if discard succeeds.
It installs pinned K3s and Helm, sets kubeconfig permissions to `0600`,
checks Secret encryption and labels the ready storage node. Expect one
`Ready` node and an active `secretbox` key. Keep the administrator kubeconfig
at `/etc/rancher/k3s/k3s.yaml` protected. If managing releases from a separate
workstation, follow the [K3s access guide](https://docs.k3s.io/cluster-access).
Transfer the file securely, keep permissions at `0600` and point the copy
at the server's private DNS name covered by its certificate.

The [server initializer](../../scripts/init-server.sh) installs the
[GitHub CLI package](https://packages.debian.org/trixie/gh) with the other
host prerequisites. Only application setup with
[`--latest-release`](../application-chart.md#choose-release-inputs)
requires GitHub CLI authentication.

Reruns require the pinned K3s version, compatible encryption and no K3s
environment overrides. Stop on partial state or missing data and investigate
before retrying. The initializer checks both services before creating any
missing data directory. An existing corresponding volume or claim, or a failed
lookup, stops creation. Verify the backing filesystem is mounted even when the
directories exist. Setup does not delete the cluster or its data.

To add missing host packages such as `gh` on a managed server, run
`sudo bash scripts/init-server.sh` from the updated copy. It checks the
existing K3s installation and encryption before installing missing packages.
It also checks storage, labels the node and ensures the pinned Helm version.
This command does not upgrade the platform release or publish the gateway.
On an enrolled backup host it validates the configuration and updates the
disk handler, watcher and drive trigger. Run managed setup with the matching
scripts to install the schedule and exporter template. See
[backup upgrades](backup-restore.md#install-or-upgrade-the-exporter).

1. Setup selects the latest private chart from
   `oci://ghcr.io/hehmde-lab/home-platform/charts/home-platform`, prints its
   version and source commit, and uses that version for every stage in this run.
   It prepares the platform and Tailscale namespaces.
   Setup requires a published chart supporting the shared gateway provider. On ARM64 it also checks for managed Atlas support. By default it resolves the promoted Atlas `:latest` tag with the Helm login and prints the digest used throughout the run. Rerun setup to pick up new Atlas releases even when the chart has not changed.
2. It creates or reuses administrator Secrets for PostgreSQL and Silo and
   the Tailscale operator credentials. It installs the base release and waits
   for the operator. Revoke the temporary Tailscale API token after use.
3. Setup discovers the tailnet DNS suffix and upgrades the release to
   initialize Authentik. The bootstrap Job establishes the
   [administrator identity](../platform-chart.md#administrator-identity)
   and scoped reconciler credentials. Setup waits for Jobs and rollouts.
   The configured HTTPS origin is reserved for the gateway. A fresh setup
   installs the registration guard, then mounts the protected blueprint files.
   On ARM64, setup also installs [Atlas](../platform-chart.md#atlas) after
   identity bootstrap unless explicitly disabled. Verify the registry credentials
   can pull `ghcr.io/hehmde-lab/home-platform/atlas`. Managed discovery lists
   Deployments, CronJobs, Jobs, Services, Ingresses and NetworkPolicies across current and future
   namespaces. [Monitoring](../platform-chart.md#atlas-metrics) also lists
   Pods, ReplicaSets and PodMetrics in that scope by default. Review the
   [discovery scope](../platform-chart.md#discovery-and-access) before an upgrade.
   Explicit namespace lists and `atlas.metricsEnabled=false` survive upgrades.
   With the managed image, setup enables [manual runs](../platform-chart.md#manual-runs)
   for the platform administrator unless `atlas.manualRunsEnabled` was explicitly
   set to `false`. Manual runs require the protected Atlas route and each application
   must approve its own CronJobs.
   Full setup advances through the [gateway stages](tailscale-access.md#managed-setup)
   automatically. Verify the resulting access, DNS and TLS before onboarding applications.
4. On ARM64, after the final stage, setup installs or updates the [host collector](../platform-chart.md#atlas-metrics)
   when Atlas monitoring is active. It runs the collector once and enables
   the systemd timer. When Atlas or monitoring is disabled, setup stops and
   disables an existing collector timer.

## 3. Verify the result

```bash
sudo env KUBECONFIG=/etc/rancher/k3s/k3s.yaml helm -n platform history home-platform
sudo k3s kubectl -n platform get pvc,deployments,jobs,services,networkpolicies
sudo k3s kubectl -n platform get configmap platform-bootstrap
sudo k3s kubectl -n platform get secret platform-authentik platform-authentik-reconciler ghcr-pull
sudo k3s kubectl -n tailscale rollout status deployment/operator --timeout=10m
```

Expect a deployed release, bound volumes, ready PostgreSQL, Silo and
Authentik server and worker, and completed initialization Jobs. Confirm
the operator registered in the tailnet. Review Silo browser origins and
restrict them to approved clients before exposing an application.
For first sign-in, the initial `akadmin` password is in the
`bootstrap-admin-password` key of `platform/platform-authentik`.
Retrieve it through a protected Secret viewer and keep it out of logs.

Protect `/root/home-platform-credentials`, the Kubernetes Secrets, Authentik
identity and K3s recovery material in a [verified off-host backup](backup-restore.md).
Next, [prepare private access](tailscale-access.md) and
[onboard the application](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md).

## Reruns and failed upgrades

Running setup again can upgrade a managed release. Review chart changes and
verify backups first. It carries existing values forward and keeps the
identity origin. It does not migrate databases or compare all resource changes.

If host metrics setup fails after Helm succeeds, check
`sudo journalctl -u atlas-host-token -u atlas-host-metrics -n 20` and the
[publisher permissions](../platform-chart.md#atlas-metrics). Fix the cause
and rerun setup with `--platform-only` to preserve the gateway stage.

If Helm reports a single conflict with `helm` on the `platform-atlas` container
image, repeat the original setup command from the updated checkout. Full
setup continues through gateway publication. Keep the original stage for
maintenance runs. Setup checks the [Atlas recovery conditions](../platform-chart.md#atlas-image-recovery)
before retrying the upgrade.

If DNS discovery failed after the base release deployed, check the operator
and its API permissions before retrying. For other failures, inspect Helm
history, resource ownership, volumes and namespace events. Setup stops for
unmanaged releases, other failed or pending upgrades, downgrades, legacy database resources
or missing Silo state. A partial installation can leave the management marker
without a usable release. Preserve that state while planning recovery. Avoid
forced adoption, blind rollback or deleting volumes to get past a check.
