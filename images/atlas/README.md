# Atlas

Atlas serves the administrator's architecture map and optional CronJob controls at `/atlas/` and redirects `/atlas` there. Go embeds the HTML, CSS, JavaScript and SVG assets in one executable. The UI requires no frontend build, external requests, database or persistent volume.

## Local preview

Use Go 1.26 or later. From this directory run

```sh
go test ./...
go vet ./...
node --test *.test.mjs
go run . -demo
```

Open [the demo](http://127.0.0.1:3000/atlas/). This mode binds only to IPv4 loopback and displays a labeled sample graph. It skips authentication and never reads cluster credentials. Keep it local.

## Discovery

Atlas embeds a 96 × 96 PNG of [its mark](web/mark.svg). The dashboard can load `/atlas/.well-known/app-icon.png` with GET or HEAD before sign-in. The map omits this exact static route from the Atlas lock indicator. The UI, inventory, event stream and manual runs still require the administrator identity.

The map places ingress classes, Traefik and the Authentik server together under **Access**. **Applications** shows releases, Atlas and routed standalone workloads. Expand a release to inspect its components. **Storage** shows PostgreSQL, Silo and **Backup** when the backup namespace is in scope. Open **Infrastructure** for supporting workloads such as the Authentik worker, gateway helpers and cluster services. Search includes all four sections.

An application can supply its own [project icon](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/platform-contract.md#application-icons). Atlas reads the `home-platform.hehmde.dev/app-icon-path` annotation on component Deployments and accepts only a same-origin `/<base>/.well-known/app-icon.png` path. Missing and failed icons use a generic mark. The icon route belongs to the gateway helper and does not determine application protection.

In production the service uses the in-cluster service account through client-go. Every 30 seconds after the previous read finishes it lists the following resources in the authorized namespaces. A failed read invalidates the inventory and returns HTTP 503 until a complete refresh succeeds.

| Source | Interpretation |
| --- | --- |
| Deployment | One node per namespace and Deployment name, with ready and desired replica counts. |
| CronJob and Job | A scheduled component shows its expression, time zone, suspension, activity, last scheduled start and success, and up to five retained Jobs. Scheduled runs match the controller UID. Manual runs match the source UID and name in the same namespace. |
| Application labels | Group by namespace, `app.kubernetes.io/instance` and `app.kubernetes.io/name`. Show `app.kubernetes.io/component` inside the group. Deployments without the full label set remain standalone. |
| Ingress and Service | Follow the backend Service in the same namespace and match its selector against Deployment pod template labels. A class can represent a gateway without a visible Deployment. |
| NetworkPolicy | Show explicit ingress or egress grants between selected pod templates. Match local peers and peers with an exact Kubernetes namespace name. |

Atlas combines an exact base path and its trailing-slash prefix into one route when the same Ingress host rule sends both to the same Service and port. Select a resource to see both matches. A route and a NetworkPolicy between the same workloads have separate lines. Policies use visible Deployment and CronJob Pod templates. Scheduled components contribute no replicas or routes.

### Backup

The **Backup** card represents the `home-platform-backup` CronJob in the namespace of the same name. Its request Pod has no storage access. Atlas also matches the fixed exporter labels enforced by the host against the discovered NetworkPolicies in `platform`. The resulting links identify the temporary exporter and distinguish each service's ingress from the exporter's egress. Include both namespaces to see these grants.

Open **Backup** for the schedule, runs and [drive readings](../../docs/runbooks/backup-restore.md#run-and-monitor). The latest success includes retained manual and disk connection Jobs in addition to the CronJob's last recorded success. **Connected** in run history identifies a disk connection trigger. Historical Jobs can expire.

## Live monitoring

With [monitoring enabled](../../docs/platform-chart.md#atlas), open the server summary above the map or list for CPU in cores, memory, uptime, CPU temperature and disk space. The summary shows the fullest filesystem. A shared disk appears once. Memory used is Linux total minus available memory. The backup drive has its own readings.

Application and storage cards show usage against the combined limits of running Pods. Narrow maps show percentages when a limit exists. Switch to List for the breakdown, or open a component for requests, limits and sample time. CPU uses cores (0.1 is 100 millicores), RAM uses the container working set. An uncapped container makes that resource uncapped for the group unless a Pod limit applies. Idle schedules contribute nothing. Backup metrics describe the request Pod only.

The administrator UI polls `GET /atlas/api/metrics` separately from the inventory. Missing or old readings appear as a dash or unavailable. The map remains usable when the host publisher or Metrics API is down. Demo mode supplies sample readings. Atlas keeps no history.

## Manual execution

Open a scheduled component and confirm **Run now** to start one extra Job. The action requires [platform and application opt-in](../../docs/platform-chart.md#manual-runs). Suspended and busy components have no action. Check the recent runs after an inventory refresh. A successful Job indicates that the process finished successfully. It can include a worker that found nothing to process.

One Atlas process serves the map and `POST /atlas/api/runs` through the same administrator UID check. The action is available only when `ATLAS_MANUAL_RUNS=true` with a valid HTTPS `ATLAS_ORIGIN` in cluster mode. Atlas checks the exact origin, JSON content type and an explicit action header. Demo mode never registers the action.

The request carries the namespace, CronJob name and observed revision. Atlas reads current Kubernetes state, checks eligibility and derives one deterministic Job name from the source UID, resource version and retained runs. Concurrent submissions of the same revision conflict. No template overrides are accepted. Atlas logs a pseudonymous actor, target, Job name and HTTP result. Job history expires independently of the audit log.

The Authentik lock shows **Yes** when every visible Ingress route to an application references the platform’s Authentik middleware on Traefik. Atlas recognizes the namespace’s `platform-forward-auth` reference and the platform’s `atlas-auth` reference. **No** means one or more routes lack that reference. Select a component to check individual routes. Apps without resolved routes have no indicator. Atlas does not inspect middleware definitions or test sign-in. Other access controls may still apply.

A route or grant cannot prove traffic, effective reachability or application health. Replica counts come from Deployment status. The graph omits standalone Pods, StatefulSets, selectorless Services, wildcard peers, IP blocks and unresolved targets. A Tailscale ingress appears when the corresponding Ingress and its Traefik backend are visible. The identity portal and its policies can appear separately from the application's routes.

## Deploy

Use the [platform chart instructions](../../docs/platform-chart.md#atlas) to select the image and discovery scope. A list of existing namespaces restricts discovery. Cluster-wide discovery includes future namespaces. The chart sets `ATLAS_NAMESPACES` and supplies `ATLAS_ADMIN_UID` from the retained bootstrap identity.

On a prepared gateway the same Helm upgrade can install Atlas and its protected route. Use `atlas.routing: disabled` for an internal deployment. The service listens on port 8080. Only the non-sensitive `GET /healthz` endpoint skips the UID check.

Traefik must remove caller-supplied identity and copy the Authentik response UID on the isolated route. The UID header alone is not a credential. Never expose the Service directly. All applications sharing the hostname must be trusted because they share a browser origin. Atlas relies on a working outpost and the administrator being admitted by its provider. It does not provision another provider or occupy another application registration slot.

The browser reads `GET /atlas/api/graph` and subscribes to `GET /atlas/api/events` for refresh notifications. The stream reconnects every minute to repeat gateway authorization. The graph omits raw Kubernetes objects, environment variables and credentials. Do not put secrets in names or route paths.

For a local ARM64 image build run `docker build --platform linux/arm64 -t atlas:local .`. The production workflow builds from this directory. Follow [image selection](../../docs/images.md) before enabling the chart.

## Icons

The Authentik, PostgreSQL, Tailscale and Traefik marks come from [Dashboard Icons](https://github.com/homarr-labs/dashboard-icons/tree/main/svg). Product marks belong to their respective owners.
