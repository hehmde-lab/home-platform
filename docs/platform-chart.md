# Shared platform chart

Install one `home-platform` release in `platform`. It supplies storage, PostgreSQL, Silo and access controls. The [application chart](application-chart.md) installs app workloads and requests access to shared services.

[Default values](../helm/home-platform/values.yaml) · [Templates](../helm/home-platform/templates) · [Managed installation](runbooks/debian-bootstrap.md)

## Implemented resources and options

| Values | Effect |
| --- | --- |
| `platform.namespace` | Resources use `name: platform`. Leave `create: false` when setup prepares the namespace and Secrets. Identity bootstrap requires the standard namespace. |
| `storage.class` and `storage.nodeSelector` | The static `platform-local` StorageClass uses `WaitForFirstConsumer`. Local volume affinity and workload placement use the node label `home-platform/storage=true`. |
| `storage.postgres` and `storage.silo` | Each creates a retained local volume and a named claim. Defaults are `50Gi` at `/var/lib/platform/postgres` and `1500Gi` at `/var/lib/platform/silo`. Capacities do not limit filesystem use. |
| `postgres` and `silo` | Each enabled service creates a Deployment and internal Service. Configure `image`, `resources` and `adminSecret` references. Keep one replica per directory. Gateway mode requires `postgres:5432` and `silo:9000`. |
| `silo.corsAllowedOrigins` | Replace the browser origin list with approved origins for direct cross-origin S3 requests. Authorization still requires valid credentials or a signature. |
| `networkPolicy` | Defaults to deny incoming traffic with exceptions for selected clients. App releases add service-specific Pod selectors. Namespace lists broaden access. `siloIngressPodSelector` limits ingress clients within `siloIngressNamespaces`. |
| `tailscaleOperator.enabled` | Asks the K3s Helm controller to install the pinned operator in `tailscale`. Requires the operator OAuth Secret. |
| `identity.authentik` | Enables a PostgreSQL database Job, server, worker, MFA blueprint and network policies. `bootstrap.automated` adds credential and administrator initialization. The registration guard, slot and reconciler are separate options. |
| `authorization` | Enables shared routing and admission protections. In `applicationOwnedGateway` mode the platform supplies the portal, isolation and routing guard. The app owns its registration, guards and routes. |

The chart defaults leave the operator, Authentik and gateway disabled. The setup script enables the first two. See [images](images.md) for dependencies and [private access](runbooks/tailscale-access.md) for the separate gateway stages.

### Required Secrets

Managed setup prepares these namespace-local credentials. For direct Helm installations supply the corresponding Secrets before the workloads start. Never pass credential values through Helm.

| Namespace and Secret | Purpose |
| --- | --- |
| `platform/platform-postgres-admin` | PostgreSQL administrator key `POSTGRES_PASSWORD` |
| `platform/platform-silo-admin` | Silo administrator keys `MINIO_ROOT_USER` and `MINIO_ROOT_PASSWORD` |
| `platform/ghcr-pull` | Private image pulls. The application chart references it separately for provisioning Jobs. |
| `tailscale/operator-oauth` | OAuth credentials when enabling the operator |

With automated identity bootstrap, the protected Job manages `platform-authentik` and `platform-authentik-reconciler` in `platform`. Keep PostgreSQL data and identity credentials recoverable together.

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

1. Follow [Debian setup](runbooks/debian-bootstrap.md) to prepare encrypted K3s, storage, registry access and Tailscale. On the initialized server, run `sudo bash scripts/setup-home-platform.sh`. It selects the latest published private OCI chart, validates the version and source commit, and uses that version throughout setup.
2. On first installation the script deploys the data services and operator, discovers the tailnet domain and upgrades the release with Authentik bootstrap. It waits for Jobs and checks server, worker and operator rollouts. Verify bound claims and [administrator identity](#administrator-identity) before onboarding.
3. For a managed upgrade, review the target chart against the installed manifest and values. Verify [backups](runbooks/backup-restore.md), rehearse recovery and schedule downtime. Rerun the same script. It merges saved values over new defaults and preserves the existing identity origin.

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

- **Setup refuses an upgrade.** Check `helm history home-platform -n platform`, release status and resource ownership. Unmanaged or failed releases, downgrades, legacy database resources and missing Silo state require separate recovery. Preserve the existing data and credentials.
- **Claims remain pending.** Check the node label, prepared paths and claim names. The storage creation flags are independent of server enablement. A path or size change cannot migrate data.
- **An upgrade partially applied.** Compare the failed revision and last working manifest with live resources. Check controller ownership before retrying. Avoid forced replacement, chart-wide adoption or automatic rollback. Rehearse any ownership transfer before removing resources from an old release.
