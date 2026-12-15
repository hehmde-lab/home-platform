# Application chart

Install one `application` release per app using its own non-secret `platform-values.yaml`. A trusted operator reviews the full release because it can create Jobs, policies and registration resources outside the app namespace.

[Default values](../helm/application/values.yaml) · [Templates](../helm/application/templates) · [Naming conventions](../helm/application/README.md) · [Complete example and installation](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md)

## Start with one component

The [sample values file](examples/application-values.yaml) defines an API with PostgreSQL, a private Silo bucket and a non-secret log setting.

An empty values file creates no workloads. Save the following as `../example-app/platform-values.yaml` relative to the `home-platform` checkout. The release name supplies the application name in the default image path. Pin a reviewed digest before installation.

```yaml
components:
  web:
    probes: web
```

```sh
values=../example-app/platform-values.yaml
helm lint ./helm/application -n example-app -f "$values"
helm template example-app ./helm/application -n example-app -f "$values"
```

Expect an `example-app-web` Deployment using `ghcr.io/hehmde-lab/example-app/web:latest` and a ClusterIP Service. Requests on Service port 80 reach container port 8080. The [onboarding example](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md) adds an API, runtime configuration, PostgreSQL, Silo and a staged gateway.

## Implemented resources and options

| Values | Effect |
| --- | --- |
| `components.<name>` | Each lowercase DNS label creates a Deployment and Service named `<release>-<name>`. The container port is named `http`. Select `probes: web` or `probes: spring` for standard HTTP checks, or specify Kubernetes probes. Set resources and scheduling as needed. |
| `components.<name>.config` | Choose [platform variable groups](../helm/application/README.md#component-configuration) with `uses` and add non-secret scalars under `env`. Omit the block for a component that needs neither. Use component-level Kubernetes `env[].valueFrom` for additional Secret references. |
| `componentDefaults` and `containerSecurityContext` | Defaults include one replica, ports 80 and 8080, `runAsNonRoot: true`, all capabilities dropped, runtime-default seccomp and no privilege escalation. Component fields override matching defaults. Workloads disable automatic ServiceAccount token mounting. |
| `imageRepositoryRoot` | Defaults to `ghcr.io/hehmde-lab`. Repositories default to `<root>/<app>/<component>`. `image.digest` takes precedence over `image.tag`. Pull policy defaults to `IfNotPresent`. Use [published digests](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/ci-cd.md) for deployment. |
| `registryPullSecret` | Opts into a workload pull Secret (default `ghcr-pull`). Application setup reuses a valid Secret or prompts for separate GHCR read credentials; provisioning uses its own platform namespace Secret. |
| `configMaps` and `applicationConfig` | Existing releases may use named maps or the conventional app ConfigMap. Use string data and reference Secrets separately. `mediaBucketKey` inserts the effective bucket name. |
| `platform.namespace`, `postgres`, `silo` and `tooling` | Operator settings for provisioners. Match endpoints, administrator Secret references and [images](images.md) to the platform. The namespace is a string, default `platform`. |
| `config.uses: [bootstrap]` or legacy `platformBootstrap.enabled` | Copies the [verified administrator UID](platform-chart.md#administrator-identity) into an immutable local `platform-bootstrap` ConfigMap. Requires a connected Helm installation. |

## Provision data services

Enable each service independently under `infrastructure`. Both are off by default. The chart derives `name`, `namespace`, `credentialsSecretName` and `provisionerServiceAccountName` by default. Preserve existing identities with explicit overrides. These four names must be lowercase DNS labels of at most 30 characters, including derived names. The namespace must match the Helm release namespace.

| Service | Required inputs beyond `enabled: true` | Restricted Secret keys |
| --- | --- | --- |
| `database` | `username` of up to 32 letters, digits or underscores. The database name defaults to the app name with hyphens replaced by underscores. | `POSTGRES_USERNAME` and `POSTGRES_PASSWORD` |
| `media` | A positive `quota` such as `10GB`. The bucket defaults to `<app>-media` and the policy to the bucket name. | `SILO_ACCESS_KEY` and `SILO_SECRET_KEY` |

For example, the release `example-app` provisions `example_app` and uses it in `POSTGRES_URL`. If set, `nameOverride` supplies the app name. Set `infrastructure.database.name` explicitly when preserving a different existing database or when `useNameConventions` is disabled. Database names follow the same character and length limits as usernames. Changing the name does not migrate data.

Request `database` or `media` in each consuming component's `config.uses`. The chart uses that list for both the Service ingress policy and the consumer's environment. If no component requests a given service, declare its clients using one nonempty `clientComponents` or `clientPodSelectors` list. Mixing the two approaches for a service fails rendering. Access policies match both the app namespace and selected Pods. Other network policies can broaden access.

The release creates a platform ServiceAccount, app Role and RoleBinding, access policies and a Silo policy ConfigMap when needed. Revision-specific Jobs run alongside workloads. They create or check the restricted Secret, provision the requested services, validate database ownership and login, and apply bucket permissions and quota. The app runs migrations.

Use `infrastructure.runProvisionJobs: false` only for a reviewed handoff of existing resources. It skips credential and service Jobs while keeping permissions and policies. Confirm the Secret, database, account, grants, bucket and quota already match.

## Choose routing

- **Shared gateway** — `gateway.registration.enabled` installs the app blueprint and admission guards. Keep `gateway.routes.enabled` false while verifying import, access policy and outpost assignment. The release selects a protected slot and retains it across upgrades. Each app uses its own path on the portal host. Activation requires live checks and a separate upgrade. See [gateway requirements](../helm/home-platform/AUTHORIZATION.md).
- **Standalone Tailscale** — `tailscaleIngress` targets one Service. Supply its name and port, the Ingress name, tags, hostname and matching MagicDNS FQDN. For a named entry in `configMaps`, `endpointKey` sets the HTTPS origin or `endpointListKey` appends it to an existing comma-separated list.
- **Traefik routes** — Enable each `routes` entry and its desired hosts. Set the path, Service, port, host and entrypoint. Prefix stripping defaults on and requires `middlewareName`. Put the Ingress and any TLS Secret in the target Service namespace.

For the shared gateway, use the portal's exact HTTPS `.ts.net` origin without a port or path. Declare the [protected paths](#protected-component-paths) relative to the application slug.

Standalone routes do not add Authentik protection. Never create a second path around a protected gateway.

## Install, upgrade and troubleshoot

Before upgrading to the non-root default, select [application image digests](images.md#application-images) that declare a numeric non-root user. Rebuild incompatible images first. The chart leaves the UID to the image by default. Kubernetes can refuse to start a container if it cannot verify a non-root UID. Check workload readiness after the upgrade.

Follow [onboarding](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md) for the reviewed OCI install and activation commands. For later upgrades, compare the intended release with the installed resources in both namespaces. Keep the same chart version and workload digests across a registration and activation pair. Wait for Jobs and workloads, then check member access, denial and signed media.

- Offline renders cannot verify registration, route activation or administrator lookup. Use a connected administrator context for those stages.
- An existing Secret must include all requested keys, the matching database username and an alphanumeric database password when applicable. Jobs do not repair partial credentials.
- Changing resource names does not migrate data. Uninstall leaves the generated Secret and external accounts and data behind. Verify backups and rehearse transfer before removing resources from an older release.

## Protected component paths

Declare as many workloads as needed under `components`. List only the paths to expose under `gateway.routes.paths`. A single UI or API is enough. Multiple paths may target the same component. All Services stay internal (`ClusterIP`). The chart denies ingress to the application and adds one Traefik allowance per routed component on its target port during activation.

| Field | Meaning |
| --- | --- |
| `path` | Unique prefix relative to the app slug. Use `/` or slash-separated segments of ASCII letters, digits, `_` and `-`. No trailing slash except for `/`. |
| `component` | Existing key in `components`. Its `service.port` and `service.targetPort` can differ from those of other components. |
| `type` | `ui` for interactive sign-in or `api` for non-redirecting authentication errors. Both require the shared session and app users group. |

Traefik strips only `/<app>`. A request for `/<app>/api/orders/7` reaches the selected service as `/api/orders/7`. A longer nested prefix takes precedence. Avoid sibling names like `/report` and `/reports` if Traefik uses character-based prefix matching. Each component remains responsible for authorization to its data.

The portal launches `/` if present, otherwise the first UI path, otherwise the first API path. For an API entry it starts the outpost session with a fixed return URL to that path. A single `{ path: /api, component: orders, type: api }` entry exposes only `/<app>/api`.

For signed URLs, the issuing component requests both `media` and `gateway` in `config.uses`. This enables a separate `/signed-media/<app>` route to Silo, even if the signer is internal. Requesting the two groups on separate components leaves that route disabled. Without database or media provisioning the gateway egress policy denies outbound traffic.

**Migration.** Upgrade the application chart before using `paths`. Older charts can ignore the list. Existing `gateway.routes.ui`, `gateway.routes.api` and `gateway.routes.apiOnly` declarations remain supported together under their original rules. When switching to `paths`, remove those fields and `gateway.media` from all inputs. Keep `gateway.routes.enabled` under operator control. Follow the [reconciler upgrade order](../helm/home-platform/AUTHORIZATION.md#upgrading-the-gateway-reconciler) before choosing a custom launch path.

## Deploy a protected application

For an application whose components are all published by its `publish-images.yml` workflow, a trusted operator can select the latest successful publication without retaining values files:

```bash
scripts/setup-application.sh --app example-app --latest-release owner/example-app
```

This requires authenticated GitHub CLI access, Helm, kubectl and Python 3. It downloads the run's retained release-manifest artifact and the application values at its source commit. It verifies release identity, component names and image digests. A successful run does not mean its scan findings have been approved. Missing or expired artifacts stop deployment. The script registers routes closed and then activates them using automatic revision evidence. The selected commit must declare the `config.uses` groups or legacy gateway key mappings expected by the published images. Publish a new release when the configuration changes. Applications with components excluded from the image publication are not supported by this option.

Use a trusted Home Platform checkout with the local `helm/application` chart matching the installed platform. The [managed gateway](runbooks/tailscale-access.md#managed-setup) and reconciler must be ready. Run as a trusted operator with Helm, kubectl, Python 3 and the intended kubeconfig. The default is `/etc/rancher/k3s/k3s.yaml`.

Use `--app NAME` to select the release, namespace and sibling `../NAME/platform-values.yaml`. Without it, setup prompts for the application name. Use `--values FILE` for another location and `--overrides FILE` for reviewed settings such as image digests. Repeat overrides on each deploy or registration because the script resets release inputs. When registry access is enabled, setup reuses a valid application Secret or prompts for separate GHCR read credentials. The platform pull Secret stays in its own namespace. Existing `APP_NAME`, `APP_VALUES_FILE` and `APP_OVERRIDES_FILE` environment variables remain supported; command-line inputs take precedence.

The script reads the host from `platform/platform-authentik-portal` and pins `gateway.origin` to that HTTPS origin for both stages. Application releases create no additional Tailscale endpoints. The slug is the release name unless `nameOverride` is set. Keep it unique and immutable. Paths belonging to the portal and other platform services are reserved.

| Request for the example release | Access |
| --- | --- |
| `/example-app/` | Shared sign-in and `example-app-users` membership |
| `/example-app/api/` | Same checks, then backend authorization |
| `/example-app/api/reports/` | Same checks, then the reports service on port 90 |
| `/signed-media/example-app/` | Short-lived Silo signature after the app checks access |

Serve assets under the app prefix and use app-specific cookie paths. Request `gateway` on components that need the portal origin and sign-out URL. This example extends the [sample](examples/application-values.yaml) with three routed components and an internal worker, keeping the existing infrastructure block.

```yaml
components:
  api:
    probes: spring
    config:
      uses: [database, media, gateway]
      env: { LOG_LEVEL: info }
  web:
    probes: web
  reports:
    service: { port: 90, targetPort: 9090 }
  worker: {}

gateway:
  registration: { enabled: true }
  routes:
    paths:
      - { path: /, component: web, type: ui }
      - { path: /api, component: api, type: api }
      - { path: /api/reports, component: reports, type: api }
```

Keep registration enabled so a direct Helm install closes ingress during registration. Setup supplies the origin and controls reconciliation and route activation. For an offline render only, pass `--set gateway.registration.enabled=false --set-string gateway.origin=https://portal.example.ts.net` and omit bootstrap from the test input. Inspect the [standard environment names](../helm/application/README.md#component-configuration). Change the application and declaration together when migrating from legacy ConfigMap key mappings. The [migration procedure](../helm/home-platform/AUTHORIZATION.md#migrate-from-per-application-providers) applies to existing per-app providers.

For a first deployment, register with routes closed and inspect the shared provider, outpost assignment and app-specific users-group binding.

```bash
scripts/setup-application.sh register --app example-app --overrides /path/to/reviewed-values.yaml
```

Activation reuses the registered values and verifies evidence for the preceding Helm revision.

```bash
scripts/setup-application.sh activate --app example-app
```

The default deploy mode installs registration with routes closed and then activates them after the automatic revision evidence check.

The evidence check does not test membership, MFA, recovery or nonmember denial. Successful image publication can include HIGH or CRITICAL scan findings.

Run both stages in one invocation. A failed first stage stops deployment.

```bash
scripts/setup-application.sh --app example-app
```

Routine reruns preserve active routes and check the previous evidence. For the migration from the single-slot verifier, a changed blueprint or reviewed recovery from a failed release, schedule downtime and run `scripts/setup-application.sh register --app example-app --allow-route-downtime`, then recheck and activate. Inspect failed hooks and any retained [outpost lock](../helm/home-platform/AUTHORIZATION.md#outpost-lock) first. A failed post-upgrade hook can leave routes active. Confirm one app cannot use another app's group membership, check signed media, and test direct service denial after each change.
