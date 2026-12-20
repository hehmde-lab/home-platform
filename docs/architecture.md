# Home Platform architecture

A Debian 13 host runs K3s. One platform release shares PostgreSQL, Silo object storage and an identity service across applications. A separate release per app supplies its workloads and declares which services it needs. The [platform contract](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/platform-contract.md) defines who approves and maintains each resource.

## Implemented

| Layer | Components and responsibilities |
| --- | --- |
| Host | [Server initialization](runbooks/debian-bootstrap.md) prepares persistent directories, K3s with encrypted Secrets, Helm and the storage node label. Operators can save [GitHub release tokens](application-chart.md#choose-release-inputs) per repository in the setup account's private home directory on the host. |
| Cluster | K3s supplies cluster networking, DNS, Traefik and the Helm controller. The controller installs the Tailscale operator when requested by the platform release. |
| `platform` namespace | PostgreSQL and Silo each have an internal Service and a retained local volume. Authentik uses its own PostgreSQL database, server, worker and embedded outpost for authentication. |
| App namespace | Deployments, Services, runtime configuration and restricted credentials belong to one app. Application containers default to the [image's numeric non-root user](images.md#application-images). The release can also create provisioning Jobs and access policies in `platform`. |
| Atlas | One [administrator service](platform-chart.md#atlas) displays workloads and starts [approved CronJobs](platform-chart.md#manual-runs). Managed ARM64 setup defaults to all namespaces and enables manual runs with the managed image when the protected route is active. Both functions share the Pod's Kubernetes identity. Disabling manual runs selects a discovery-only identity. |

The [platform chart](platform-chart.md) defaults to storage and data services with admission controls. Managed setup selects one private GHCR chart version for the run and enables the operator and Authentik bootstrap. On a fresh installation, `--platform-only` leaves the gateway disabled. A full run automatically advances through isolation, gateway activation and tailnet publication, rechecking the release and security prerequisites at each stage. Application releases own their routes.

### Request paths

Automated identity bootstrap manages the [Atlas dashboard entry](platform-chart.md#atlas) alongside the protected route. Authentik restricts the tile to the retained administrator, and Atlas checks that same UID after shared sign-in. A separate exact route lets gateway users fetch the embedded Atlas PNG without signing in. Traefik strips credentials and the incoming UID on this route.

Applications can supply [one icon](../helm/application/README.md#shared-application-icon) for the Authentik dashboard and Atlas. An exact Traefik route serves the PNG from the application's gateway Nginx service without a login. The icon is visible to anyone with gateway access. This route only serves the static file and never proxies requests to a component or the authorization listener.

When the shared gateway is enabled, Tailscale terminates HTTPS and sends requests to an isolated Traefik entrypoint. On browser requests without Authorization, Traefik removes caller-supplied identity headers and checks the session with the shared Authentik provider. A second Traefik forward-auth check calls the application namespace’s existing Nginx service. Its access listener requires a valid UID and exact membership in the app’s users group before Traefik replaces the public route prefix with the component target path. Each release owns a unique base path that defaults to its slug. A change of address keeps the existing Authentik identity and requires a new registration with routes closed. The release can expose multiple UI and API prefixes while keeping other components internal. The application enforces access to its own data.

The [mobile gateway](application-chart.md#android-access) shares each opted-in API route with browsers. A present Authorization header always excludes the browser path. Traefik sends only the credential headers and Origin to one private listener in `platform`. It checks a five-minute access JWT against cached Authentik keys and signed app groups. The listener has no Kubernetes token, administrator credential or database access. Application Pods must only accept identity from the isolated gateway.

Protected routes use Traefik IngressRoute resources. Atlas currently discovers standard Ingress objects only, so verify these routes and their authentication directly in the cluster.

For signed media, the app checks permissions and issues a short-lived URL. Traefik strips the external media prefix and forwards the request to Silo, preserving the host, method, body and query. Silo verifies the signature. Keep the bucket private.

The [application chart](application-chart.md) supports multiple independent releases. Each protected release has its own path, Authentik application blueprint, group binding and verification evidence. All releases share the portal host and one proxy provider. The worker projects a configurable number of optional files. The platform stores no application list. A single lock serializes changes to the embedded outpost. Review the [gateway procedure](runbooks/tailscale-access.md) and [security controls](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/security.md) before enabling a route.

### Data paths

| Default destination | Use |
| --- | --- |
| `postgres.platform.svc.cluster.local:5432` | SQL connections with a separate database owner per app. Each app runs its own migrations. |
| `http://silo.platform.svc.cluster.local:9000` | S3 operations using bucket-scoped credentials. The administrative console on port 9001 stays private. |
| `http://platform-authentik.platform.svc.cluster.local:9000` | Internal identity checks and administration. Protect this unencrypted connection with network isolation. |

Each data service runs one replica with a `Recreate` strategy. A restart interrupts clients. Local volumes follow the storage node and may share a filesystem. Watch actual free space because declared capacities do not reserve disk space. Node failure can interrupt every service.

### Capacity checks

[Atlas monitoring](platform-chart.md#atlas-metrics) is enabled by default when
Atlas is installed. It reads current PodMetrics and a single host snapshot.
Managed ARM64 setup installs a Debian systemd timer that publishes CPU, memory,
uptime, thermal and filesystem readings through a dedicated ConfigMap.
Atlas requires neither host mounts nor node proxy access.

Before approving a quota, compare total bucket limits with actual free space, database growth, temporary files and recovery needs. On the original 2 TB storage budget, the operating limits are 1,600 GB of aggregate bucket quotas and at least 200 GB free. Recalculate both for a different disk. Check bytes and inodes, investigate at 80% filesystem use and treat 90% as critical. These are operator checks. The charts do not enforce filesystem limits or send alerts.

### Removable backups

Scheduled, Atlas and USB requests share the [backup CronJob](runbooks/backup-restore.md). A dedicated restricted namespace isolates Atlas's permission to request a run. The chart defines the UTC schedule and retention policy. Platform setup resolves the latest promoted [exporter image](images.md) and stores its digest in the PodTemplate.

The Debian watcher serializes requests. With the enrolled disk unlocked it creates one temporary exporter Pod from the administrator-controlled template in `platform`. The exporter streams PostgreSQL dumps and Silo objects to the host through Kubernetes exec. It has no host mounts, API token or inbound service. Only the host takes the K3s snapshot, handles recovery files, operates the LUKS2 volume and writes Restic snapshots. Keep an independent copy of the keys offline.

The host publishes timestamped drive presence, temperature and filesystem usage as annotations on the dedicated `home-platform-backup` NetworkPolicy. This keeps readings separate from the CronJob revision used for manual runs. Atlas uses its existing discovery permissions. Reading the map requires no host access and leaves the drive asleep.

## Planned

Automatic off-site replication and external monitoring remain planned. The operator owns [off-host copies and recovery drills](runbooks/backup-restore.md).

## Next steps

[Prepare the server](runbooks/debian-bootstrap.md) · [Review images](images.md) · [Onboard an application](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md) · [Release workflow](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/ci-cd.md)
