# Shared platform chart

Use [platform setup](runbooks/debian-bootstrap.md#2-install-the-platform) for the full installation. The script manages one `home-platform` release in `platform` and the host services it needs. The [application setup script](../scripts/setup-application.sh) manages each [application release](application-chart.md).

[Default values](../helm/home-platform/values.yaml) · [Templates](../helm/home-platform/templates) · [Managed installation](runbooks/debian-bootstrap.md)

## Implemented resources and options

| Values | Effect |
| --- | --- |
| `platform.namespace` | Resources use `name: platform`. Leave `create: false` when setup prepares the namespace and Secrets. Identity bootstrap requires the standard namespace. |
| `storage.class` and `storage.nodeSelector` | The static `platform-local` StorageClass uses `WaitForFirstConsumer`. Local volume affinity and workload placement use the node label `home-platform/storage=true`. |
| `storage.postgres` and `storage.silo` | Each creates a retained local volume and a named claim. Defaults are `50Gi` at `/var/lib/platform/postgres` and `1500Gi` at `/var/lib/platform/silo`. Capacities do not limit filesystem use. |
| `backup.enabled` and `backup.prepareGuard` | Both default to false. After [host enrollment](runbooks/backup-restore.md#enroll-a-removable-disk) managed setup enables the daily 00:30 UTC request in the dedicated `home-platform-backup` namespace. It installs admission protection first with `prepareGuard=true`, then verifies the live guard before granting manual runs. |
| `backup.schedule` | Five-field cron expression in UTC. Defaults to `30 0 * * *`. Manual and disk connection requests are independent of this schedule. |
| `backup.retention` | Positive integer counts from 1 to 3650 for `daily`, `weekly` and `monthly`. Defaults are 14, 8 and 6. The host reads these from the export PodTemplate for each run and applies them during the next successful maintenance cycle. |
| `backup.image` | Defaults to the latest promoted ARM64 [backup exporter](images.md). Setup resolves it to a digest in `backup.resolvedImage` and verifies the live PodTemplate. An explicit digest takes precedence. Requires the standard PostgreSQL and Silo services, ingress isolation and `platform/ghcr-pull`. See [backup upgrades](runbooks/backup-restore.md#install-or-upgrade-the-exporter). |
| `postgres` and `silo` | Each enabled service creates a Deployment and internal Service. Configure `image`, `resources` and `adminSecret` references. Keep one replica per directory. Gateway mode requires `postgres:5432` and `silo:9000`. |
| `silo.corsAllowedOrigins` | Replace the browser origin list with approved origins for direct cross-origin S3 requests. Authorization still requires valid credentials or a signature. |
| `networkPolicy` | Defaults to deny incoming traffic with exceptions for selected clients. App releases add service-specific Pod selectors. Namespace lists broaden access. `siloIngressPodSelector` limits ingress clients within `siloIngressNamespaces`. |
| `tailscaleOperator.enabled` | Asks the K3s Helm controller to install the pinned operator in `tailscale`. Requires the operator OAuth Secret. |
| `identity.authentik` | Enables a PostgreSQL database Job, server, worker, MFA blueprint and network policies. `bootstrap.automated` adds credential and administrator initialization. Managed setup enables `sharedGatewayProvider` for all paths on the portal. The registration guard, worker mounts and reconciler are separate options. Set `identity.authentik.registrationCapacity` to change the number of projected registrations (default 8). A reduction cannot exclude an occupied slot. |
| `authorization` | Enables shared routing and admission protections. In `applicationOwnedGateway` mode the platform supplies the portal, isolation and routing guard. The app owns its registration, guards and routes. |

The chart defaults leave the operator, Authentik and gateway disabled. Managed setup enables the operator, identity and protected registration mounts. [Gateway setup](runbooks/tailscale-access.md) uses explicit isolation and publication steps. See [images](images.md) for dependencies and [private access](runbooks/tailscale-access.md) for the separate gateway stages.

For maintenance, `silo.replicas: 0` stops the writer while retaining its claim. Restore `1` to resume service. The enabled chart rejects other counts because the data directory supports a single writer.

Managed setup derives the Tailscale hostname, domain and authentication host from one HTTPS origin. Direct Helm installations using separate TLS hosts still need distinct `domain` and `authHost` values. The older platform-owned application routes remain available for existing releases. Follow [provider migration](../helm/home-platform/AUTHORIZATION.md#migrate-from-per-application-providers) before switching ownership.

### Required Secrets

Managed setup prepares these namespace-local credentials. For direct Helm installations supply the corresponding Secrets before the workloads start. Never pass credential values through Helm.

| Namespace and Secret | Purpose |
| --- | --- |
| `platform/platform-postgres-admin` | PostgreSQL administrator key `POSTGRES_PASSWORD` |
| `platform/platform-silo-admin` | Silo administrator keys `MINIO_ROOT_USER` and `MINIO_ROOT_PASSWORD` |
| `platform/ghcr-pull` | Private image pulls. The application chart references it separately for provisioning Jobs. |
| `tailscale/operator-oauth` | OAuth credentials when enabling the operator |

With automated identity bootstrap, the protected Job manages `platform-authentik` and `platform-authentik-reconciler` in `platform`. Keep PostgreSQL data and identity credentials recoverable together.

## Atlas

[Atlas](../images/atlas/README.md) shows the platform administrator a workload map and controls for [manual runs](#manual-runs). On ARM64, [managed setup](runbooks/debian-bootstrap.md) sets `atlas.useManagedImage=true` after identity bootstrap. The default is the [latest promoted Atlas image](images.md#publish-changed-images).

Each setup run uses the host's Helm registry login to resolve `ghcr.io/hehmde-lab/home-platform/atlas:latest` once. Setup passes the full digest reference as `atlas.resolvedImage` to every stage. A later run refreshes it even when the chart version is unchanged. If the lookup fails, setup stops before upgrading. Kubernetes pulls the image using the `ghcr-pull` Secret unless you supplied `platform.imagePullSecrets`. Both the Helm login and the pull credentials need read access to the private Atlas package.

On an existing managed ARM64 server, follow the [upgrade precautions](#install-and-upgrade), update the scripts and rerun `sudo bash scripts/setup-home-platform.sh`. With an active gateway, `atlas.routing: auto` adds the protected route at `/atlas/`. A full run also publishes the shared gateway. Use `--platform-only` to keep the existing gateway stage. Setup preserves an explicit `atlas.image` digest, `atlas.enabled: false` and `atlas.routing: disabled`.

Verify that Authentik's embedded outpost has the `platform-shared-forward-auth` provider and admits the platform administrator. This matters especially before the first protected application has run its [registration hook](../helm/home-platform/AUTHORIZATION.md). Atlas uses that shared sign-in configuration and does not assign providers itself.

With automated Authentik bootstrap, installing or upgrading the protected route also registers **Atlas** on the administrator's dashboard. The providerless application uses slug `atlas` and opens `https://<gateway-host>/atlas/`. Its `platform-atlas-administrator` policy checks the active user's UID against the retained administrator identity. Atlas independently checks the UID on requests. Verify that the administrator can launch Atlas and that a second user sees no tile and cannot open the direct URL.

The managed image supplies its [dashboard icon](../images/atlas/web/platform-icon.png) at `/atlas/.well-known/app-icon.png`. Anyone on the gateway can fetch this PNG with GET or HEAD. Traefik strips the UID, cookies and authorization headers on this exact path. Check that an anonymous GET returns `image/png` and that the map and APIs still require the administrator. Setup records the promoted image in `atlas.resolvedIconImage` so the icon route requires a matching resolved digest. Leave both resolution fields to setup. For an explicit image pin, verify that exact static endpoint before setting `atlas.customImageIconEnabled=true`.

Disabling the route or Atlas with automated bootstrap hides the managed tile and clears its launch and icon URLs. Enabling the route again restores the tile. Keep the application slug and policy name reserved for this installation. If they conflict with existing Authentik objects, review ownership and bindings before retrying. Manual identity installations manage the dashboard entry separately.

For direct Helm installs, the defaults leave `atlas.useManagedImage` off and `atlas.image` empty until identity is ready. With `atlas.useManagedImage=true` and an empty `atlas.resolvedImage`, Helm renders `:latest` with `imagePullPolicy: Always` and starts a new rollout on each Helm upgrade. A Pod restart can then pick up a newer build. Leave `atlas.resolvedImage` to the setup script. An explicit `atlas.image` digest takes precedence, followed by any previously configured `atlas.managedImage` digest. Setup skips the registry lookup for those overrides and for disabled Atlas.

### One upgrade on a prepared gateway

Use this maintenance procedure only for a deliberate Atlas image or routing override. Full setup already installs managed Atlas on ARM64. Complete the [private gateway checks](runbooks/tailscale-access.md) and verify the existing release has managed Traefik isolation, Tailscale HTTPS and Authentik authorization configured. Confirm the outpost admits the platform administrator, the retained `platform-bootstrap` identity is correct and no other route claims `/atlas` or its subpaths. Every app on the hostname must be trusted because scripts on another path share its browser origin. Confirm the platform can pull the private image and follow the [upgrade precautions](#install-and-upgrade).

Set `CHART_VERSION` to a reviewed version containing Atlas and `ATLAS_IMAGE` to the full image reference from the release, such as `ghcr.io/hehmde-lab/home-platform/atlas@sha256:<digest>`. With a connected administrator context and GHCR access, install Atlas and its protected route together.

```sh
helm upgrade home-platform oci://ghcr.io/hehmde-lab/home-platform/charts/home-platform \
  -n platform --version "${CHART_VERSION:?set the reviewed chart version}" \
  --reset-then-reuse-values --set atlas.enabled=true \
  --set-string atlas.image="${ATLAS_IMAGE:?set the full digest-pinned image}" \
  --set-string atlas.routing=enabled \
  --wait --wait-for-jobs --timeout 25m
kubectl -n platform rollout status deployment/platform-atlas
```

This preserves the gateway's publication setting. If the gateway is already published, open `https://<gateway-host>/atlas/`. To publish a previously verified gateway in that same upgrade, include `--set authorization.tailscale.publishIngress=true` in the Helm command. This publishes **all** configured gateway routes to the tailnet. Leave it false while other routes or gateway controls still need testing. Atlas never enables Tailscale Funnel.

### Routing modes

| `atlas.routing` | Behavior with an image selected and Atlas enabled |
| --- | --- |
| `auto` | Install the protected route with a configured, isolated Tailscale HTTPS gateway. Otherwise keep Atlas internal. |
| `enabled` | Require the protected route in this release. Missing prerequisites fail the Helm render. |
| `disabled` | Keep Atlas running without the route, Authentik middleware or Traefik access to the Service. |

On a fresh server, complete [identity and isolation verification](../helm/home-platform/AUTHORIZATION.md) before enabling external routing. Internal installation requires platform network policies and the administrator identity. With automated Authentik bootstrap, Atlas waits for the bootstrap Job in the same release to create the ConfigMap. A manual administrator subject must meet the [bootstrap requirements](#administrator-identity).

### Discovery and access

`atlas.namespaces: auto` follows the installation mode. Managed ARM64 setup sets `atlas.discoverAllByDefault=true`. This grants the Atlas service account permission to list Deployments, CronJobs, Jobs, Services, Ingresses and NetworkPolicies in **every current and future namespace**, including unrelated workloads. Direct Helm installs default to the `platform` namespace.

[Monitoring](#atlas-metrics) adds list access to Pods, ReplicaSets and PodMetrics in the same scope by default. Atlas can also read the single `platform/atlas-host-metrics` ConfigMap regardless of discovery scope. Discovery and metrics grant no Secret access or write permissions to Atlas. Workload specifications can contain sensitive inline configuration. Keep credentials in Secrets.

To upgrade an existing managed gateway, update the scripts and run `sudo bash scripts/setup-home-platform.sh --platform-only` after the [upgrade checks](#install-and-upgrade). The old chart's inherited `[platform]` default expands automatically. Explicit lists survive upgrades. To keep access narrow, set `atlas.namespaces` to a nonempty list of existing namespaces such as `[platform, kube-system, photos]` in a reviewed Helm upgrade before rerunning setup. The chart creates a Role and RoleBinding in each listed namespace. An explicit `["*"]` selects cluster-wide access.

Atlas discovers new Deployments and CronJobs on its next refresh when their namespaces are in scope. For a Silo policy connection, include both `platform` and the client namespace, such as `kube-system` for K3s Traefik. The map shows individual policy grants. It does not establish end-to-end access.

Helm discovers the Kubernetes API Service and endpoint addresses for the egress policy. If discovery is unavailable, supply `atlas.apiEndpoints` as a list of `address` and `port` pairs covering the API Service and its backends. Update the release when these change.

Open `/atlas/` through the gateway. Traefik uses priority `10000` for the exact path `/atlas` and prefix `/atlas/` so they take precedence over the portal and default application routes. Traefik clears the incoming UID and forwards the Authentik result. Atlas checks it against the pinned administrator subject. Keep the Service internal and restrict access to the trusted Traefik Pods. Other additive network policies, privileged host access and Kubernetes port forwarding can bypass that boundary. Restrict these capabilities to trusted operators.

### Atlas metrics

Monitoring defaults to `atlas.metricsEnabled=true` whenever the chart installs
Atlas. Managed upgrades and the [prepared gateway upgrade](#one-upgrade-on-a-prepared-gateway)
use the new default unless the release explicitly sets `atlas.metricsEnabled=false`.
Review the [additional permissions](#discovery-and-access) before upgrading,
especially with wildcard discovery. Check that any pinned image supports metrics.

After the final Helm stage, [managed ARM64 setup](runbooks/debian-bootstrap.md)
checks the installed Atlas Deployment and its Helm ownership. When monitoring
is active, setup installs or updates the host collector, runs it once and
enables `atlas-host-metrics.timer`.
On an existing managed server, follow the [upgrade checks](#install-and-upgrade)
and run `sudo bash scripts/setup-home-platform.sh --platform-only` to keep the
current gateway stage. Direct Helm upgrades and setup on other architectures
leave host units untouched.

The root token service uses the local K3s kubeconfig to mint a ten-minute
token at each refresh. The unprivileged collector receives only this token
and the server CA. Its service account can patch the named ConfigMap. It
connects to the local API over verified HTTPS at `127.0.0.1:6443`.

1. Check `kubectl top pods -A --containers` on the target cluster. Workload
   usage requires Metrics Server.
2. Check `sudo systemctl status atlas-host-metrics.timer` and
   `sudo journalctl -u atlas-host-token -u atlas-host-metrics -n 20`.
   Compare Atlas against `kubectl top` and `df -B1` on the server. Verify
   the administrator can read `/atlas/api/metrics` and a second user cannot.
   Check the publisher can patch only this ConfigMap and the Atlas service
   account cannot patch it. Neither receives node, Secret or Pod log access.

On a protected gateway, exercise admission with a Kubernetes API client
impersonating `system:serviceaccount:platform:atlas-host-publisher`. Send
`PATCH /api/v1/namespaces/platform/configmaps/atlas-host-metrics?dryRun=All`
directly with content type `application/merge-patch+json`. The publisher
cannot perform a preliminary GET. Expect success for
`{"data":{"snapshot.json":"{}"}}` and a workload policy denial for
`{"data":{"other":"denied"}}`. A different ConfigMap or a patch from the
Atlas service account must be denied by RBAC.

The host samples every 30 seconds. CPU uses a one-second interval, memory
subtracts Linux MemAvailable from MemTotal and temperature uses the hottest
supported CPU or SoC thermal zone. Filesystems are counted once by device,
in order of `/`, `/var/lib/platform/postgres` and `/var/lib/platform/silo`.
Available space excludes reserved blocks. The collector needs traversal of
parent directories to stat the default paths. Inaccessible filesystems are
omitted and custom paths are unsupported. Keep private directory permissions
intact. Readings older than two minutes expire.

To opt out, pass `--set atlas.metricsEnabled=false` at install or upgrade.
The chart removes the additional grants, service account and snapshot.
Managed ARM64 setup stops and disables the existing timer when Atlas or
monitoring is disabled. If using Helm directly, stop any installed collector
before withdrawing monitoring, removing Atlas or rolling back to a chart
without metrics.

```bash
sudo systemctl disable --now atlas-host-metrics.timer
sudo systemctl stop atlas-host-metrics.service atlas-host-token.service
```

### Manual runs

For backups, include `home-platform-backup` in Atlas discovery or use managed all-namespace discovery. The platform chart owns the CronJob, restricted namespace, default-deny networking and guarded Job creation permission there. Reserve this namespace for backup requests only. The role grants no access to the host, export Pod or credentials. Keep the admission policy and binding active as long as the runner has Job creation rights. A disconnected disk produces a failed run. See [operation and recovery](runbooks/backup-restore.md).

Managed ARM64 setup sets `atlas.manualRunsEnabled=true` after identity bootstrap on fresh installs and upgrades using the chart's managed image. Setup preserves an explicit `false`. Direct Helm installs default to `false`. Add `--set atlas.manualRunsEnabled=true` to the protected Atlas upgrade above to enable manual runs.

**Upgrading from separate workloads.** Upgrade the platform chart and [Atlas image](images.md) together. Replace any explicit split-service image pin in the same upgrade. Helm retires the old runner Deployment, Service, Ingress and NetworkPolicy. Existing application grants continue to work without re-registration. For rollback, restore the matching chart and image together. Older charts start a separate process using a flag that the combined image no longer accepts.

1. Check `kubectl -n platform rollout status deployment/platform-atlas`. One Service handles the map and `POST /atlas/api/runs` under the same protected `/atlas/` path. With manual runs and routing active, its Pod uses the existing `platform-atlas-runner` ServiceAccount. Otherwise the Pod uses the discovery-only `platform-atlas` account. The shared process has access to all grants of the selected identity. Keep all applications sharing this origin trusted.
2. Review the worker for safe concurrent starts, resource bounds and idempotency. Set [allowManualRun](../helm/application/README.md#optional-manual-runs) only on selected components. [Register and activate](application-chart.md#register-and-activate) the application with a compatible chart. The application grants Atlas permission to get the named CronJobs and list and create Jobs in that namespace. Keep the application admission policies and bindings protected throughout the grant. They restrict Job creation to the active template, generated identity labels and a 24-hour cleanup TTL. Removing a binding while the grant exists can leave unrestricted Job creation.
3. Verify the administrator can start one harmless approved Job. Check the retained run and verify the schedule is unchanged. Confirm anonymous, second-user, forged UID, foreign-origin and direct Pod requests create nothing. Test rejection of overrides, unapproved targets, stale requests and duplicate submissions. A scheduled start can race the manual request. Workers must guard against overlap themselves.
4. To disable manual runs, set `atlas.manualRunsEnabled=false` and wait for the Atlas rollout. To revoke an application grant, withdraw its opt-in through closed registration and activation. Check outstanding Jobs separately. Removing the route does not stop existing runs.

After deployment, verify that the administrator can open the map and both `/atlas/api/graph` and `/atlas/api/events`. Check that anonymous requests, an authenticated second user and a caller supplying an invented UID receive no graph or events. Confirm that a regular application Pod cannot reach the Service directly. Repeat after gateway or policy changes. To withdraw only the Atlas route, upgrade with `atlas.routing: disabled`. To remove Atlas and its discovery permissions, set `atlas.enabled: false` and reset `atlas.routing` to `auto` in the same upgrade.

## Render examples

From the `home-platform` checkout, render the minimal default release without connecting to a cluster.

```sh
helm lint ./helm/home-platform -n platform
helm template home-platform ./helm/home-platform -n platform
```

The following complete example adds the operator and identity bootstrap while keeping the gateway disabled. Save it as `example-platform.yaml`. The example IPs are **only for offline rendering**. Omit `apiEndpoints` during connected installation for automatic discovery of the Kubernetes Service and endpoints.

```yaml
tailscaleOperator:
  enabled: true
identity:
  authentik:
    enabled: true
    baseUrl: https://platform-gateway.example.ts.net
    bootstrap:
      automated: true
      apiEndpoints:
        - { address: 10.43.0.1, port: 443 }
        - { address: 192.0.2.10, port: 6443 }
authorization:
  enabled: false
```

```sh
helm template home-platform ./helm/home-platform -n platform -f example-platform.yaml
```

Check the paths, image pins, Secret references, admission rules and egress destinations. Rendering cannot verify mount permissions, API connectivity or identity setup.

## Install and upgrade

1. Follow [Debian setup](runbooks/debian-bootstrap.md) to prepare encrypted K3s, storage, registry access and Tailscale. Running `sudo bash scripts/setup-home-platform.sh` proceeds through [gateway publication](runbooks/tailscale-access.md#managed-setup) without prompting for confirmation. Setup selects the latest published private OCI chart, validates the version and source commit, and uses that version throughout the run.
2. On first installation the script deploys the data services and operator, discovers the tailnet domain and upgrades the release with Authentik bootstrap. It waits for Jobs and checks server, worker and operator rollouts. Verify bound claims and [administrator identity](#administrator-identity) before onboarding.
3. For a managed upgrade, review the target chart against the installed manifest and values. Verify [backups](runbooks/backup-restore.md), rehearse recovery and schedule downtime. Use `sudo bash scripts/setup-home-platform.sh --platform-only` to preserve the current gateway stage. Setup merges saved values over new defaults and preserves the existing identity origin.

For a separate operator-reviewed Helm change, use a connected administrator context with GHCR access. Pin the reviewed version and supply only non-secret changes. Do not use this command to bypass setup recovery checks.

```sh
helm upgrade home-platform oci://ghcr.io/hehmde-lab/home-platform/charts/home-platform \
  -n platform --version "${CHART_VERSION:?set the reviewed version}" \
  --reset-then-reuse-values -f operator-values.yaml --wait --wait-for-jobs --timeout 25m
```

## Administrator identity

Automated bootstrap initializes `akadmin` and records its UID in the immutable, retained `platform/platform-bootstrap` ConfigMap. Verify `administratorSubject` against the account in Authentik. Automated reruns reuse the existing UID.

For manual bootstrap, install the admission policy first. Then set `platformBootstrap.administratorSubject` to the verified 64-character lowercase hexadecimal UID in operator values and upgrade. The chart checks the format and existing ownership. It cannot confirm who controls the account.

Apps opt in via `platformBootstrap.enabled` and receive immutable local copies through a connected Helm installation. A UID change requires coordinated recovery of the source, copies and dependent app records. See [gateway and identity recovery](../helm/home-platform/AUTHORIZATION.md).

## Common failures

- **Helm reports one conflict with `helm` on the Atlas container image.** Follow [Atlas image recovery](#atlas-image-recovery) through normal platform setup.
- **Setup refuses an upgrade.** Check `helm history home-platform -n platform`, release status and resource ownership. Unmanaged releases, other failed or pending upgrades, downgrades, legacy database resources and missing Silo state require separate recovery. Preserve the existing data and credentials.
- **Claims remain pending.** Check the node label, prepared paths and claim names. The storage creation flags are independent of server enablement. A path or size change cannot migrate data.
- **An upgrade partially applied.** Compare the failed revision and last working manifest with live resources. Check controller ownership before retrying. Avoid forced replacement, chart-wide adoption or automatic rollback. Rehearse any ownership transfer before removing resources from an old release.

### Atlas image recovery

For a failed full setup, rerun `sudo bash scripts/setup-home-platform.sh` from the updated checkout. Full setup continues through gateway publication. If the failed run was a staged maintenance upgrade, repeat its original setup command to preserve the intended gateway stage.

When the selected managed Atlas image changes on ARM64, setup checks whether Helm's `Apply` and `Update` entries both claim the Atlas container's image. Kubernetes treats these as distinct owners even though both entries say `helm`.

Setup can retry a failed upgrade only when the latest revision reports this exact single conflict and the preceding revision is deployed. It checks the failed chart version and source against that published chart, even if a newer chart is now available. It checks the failed image against the original chart pin or that run's recorded resolution. It reads the preceding deployed revision's values and selects the current release for the retry. A custom image pin, a different live image or unexpected ownership stops automatic recovery.

Setup checks the Deployment's release metadata, UID, resource version and image before removing only the duplicate `Update` claim on that field. It verifies that `Apply` still owns the image and lets the normal Helm upgrade change the digest. If interrupted after the repair, setup can resume with `Apply` as the sole owner. No rollback or force flag is needed.

After setup, check that the latest revision is deployed and `kubectl -n platform rollout status deployment/platform-atlas` succeeds. If the checks fail, inspect Helm history and the Deployment's managed fields before making further changes.
