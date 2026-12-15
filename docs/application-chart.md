# Application chart

Install one `application` release per app using its own non-secret `platform-values.yaml`. A trusted operator reviews the full release because it can create Jobs, policies and registration resources outside the app namespace.

[Default values](../helm/application/values.yaml) · [Templates](../helm/application/templates) · [Naming conventions](../helm/application/README.md) · [Complete example and installation](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md)

## Start with one component

The [sample values file](examples/application-values.yaml) defines an API component and includes optional provisioning and routing settings in comments.

An empty values file creates no workloads. Save the following as `../example-app/platform-values.yaml` relative to the `home-platform` checkout. Replace the placeholder image before installation.

```yaml
components:
  web:
    replicas: 1
    image: { repository: ghcr.io/hehmde-lab/example-app/web, tag: "1.0.0" }
    service: { port: 80, targetPort: 8080 }
```

```sh
values=../example-app/platform-values.yaml
helm lint ./helm/application -n example-app -f "$values"
helm template example-app ./helm/application -n example-app -f "$values"
```

Expect an `example-app-web` Deployment and ClusterIP Service. Requests on Service port 80 reach container port 8080. The [onboarding example](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md) adds an API, runtime configuration, PostgreSQL, Silo and a staged gateway.

## Implemented resources and options

| Values | Effect |
| --- | --- |
| `components.<name>` | Each lowercase DNS label creates a Deployment and Service named `<release>-<name>`. The container port is named `http`. Set replicas, image, service ports and any probes, resources, scheduling, `env` or `envFrom` references. |
| `componentDefaults` and `containerSecurityContext` | Component settings override shared defaults. Workloads disable automatic ServiceAccount token mounting. Review the full security context if replacing its defaults. |
| `imageRepositoryRoot` | Derives repositories as `<root>/<app>/<component>` when omitted. `image.digest` takes precedence over `image.tag`. Pull policy defaults to `IfNotPresent`. Use [published digests](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/ci-cd.md) for deployment. |
| `registryPullSecret` | Opts into a workload pull Secret (default `ghcr-pull`). Application setup reuses a valid Secret or prompts for separate GHCR read credentials; provisioning uses its own platform namespace Secret. |
| `configMaps` and `applicationConfig` | Declare named maps or enable the conventional app ConfigMap. Use string data and reference Secrets separately. `mediaBucketKey` inserts the effective bucket name. |
| `platform.namespace`, `postgres`, `silo` and `tooling` | Operator settings for provisioners. Match endpoints, administrator Secret references and [images](images.md) to the platform. The namespace is a string, default `platform`. |
| `platformBootstrap.enabled` | Copies the [verified administrator UID](platform-chart.md#administrator-identity) into an immutable local `platform-bootstrap` ConfigMap. Requires a connected Helm installation. |

## Provision data services

Enable each service independently under `infrastructure`. Both are off by default. Use `useNameConventions: true` or supply `name`, `namespace`, `credentialsSecretName` and `provisionerServiceAccountName` explicitly. These four names must be lowercase DNS labels of at most 30 characters, including derived names. The namespace must match the Helm release namespace.

| Service | Required inputs beyond `enabled: true` | Restricted Secret keys |
| --- | --- | --- |
| `database` | `name` and `username` of up to 32 letters, digits or underscores | `POSTGRES_USERNAME` and `POSTGRES_PASSWORD` |
| `media` | `bucket`, `policyName` and a positive `quota` such as `10GB`. Naming conventions can supply the first two. | `SILO_ACCESS_KEY` and `SILO_SECRET_KEY` |

For each enabled service, supply `clientComponents` or `clientPodSelectors`. Pick one nonempty list. Access policies match both the app namespace and selected Pods. Other network policies can broaden access.

The release creates a platform ServiceAccount, app Role and RoleBinding, access policies and a Silo policy ConfigMap when needed. Revision-specific Jobs run alongside workloads. They create or check the restricted Secret, provision the requested services, validate database ownership and login, and apply bucket permissions and quota. The app runs migrations.

Use `infrastructure.runProvisionJobs: false` only for a reviewed handoff of existing resources. It skips credential and service Jobs while keeping permissions and policies. Confirm the Secret, database, account, grants, bucket and quota already match.

## Choose routing

- **Shared gateway** — `gateway.registration.enabled` installs the app blueprint and admission guards. Keep `gateway.routes.enabled` false while verifying import, access policy and outpost assignment. The release selects a protected slot and retains it across upgrades. Each app uses its own path on the portal host. Activation requires live checks and a separate upgrade. See [gateway requirements](../helm/home-platform/AUTHORIZATION.md).
- **Standalone Tailscale** — `tailscaleIngress` targets one Service. Supply its name and port, the Ingress name, tags, hostname and matching MagicDNS FQDN. For a named entry in `configMaps`, `endpointKey` sets the HTTPS origin or `endpointListKey` appends it to an existing comma-separated list.
- **Traefik routes** — Enable each `routes` entry and its desired hosts. Set the path, Service, port, host and entrypoint. Prefix stripping defaults on and requires `middlewareName`. Put the Ingress and any TLS Secret in the target Service namespace.

For the shared gateway, use the portal's exact HTTPS `.ts.net` origin without a port or path. In the default mode, UI and API must be distinct components with the same container port. The required UI prefix is `/<app>` and the API sits under `/<app>/api`. The chart removes the UI prefix for both. The signed-media prefix must be separate and the configured media endpoint must equal the platform Silo service URL.

Standalone routes do not add Authentik protection. Never create a second path around a protected gateway.

## Install, upgrade and troubleshoot

Follow [onboarding](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md) for the reviewed OCI install and activation commands. For later upgrades, compare the intended release with the installed resources in both namespaces. Keep the same chart version and workload digests across a registration and activation pair. Wait for Jobs and workloads, then check member access, denial and signed media.

- Offline renders cannot verify registration, route activation or administrator lookup. Use a connected administrator context for those stages.
- An existing Secret must include all requested keys, the matching database username and an alphanumeric database password when applicable. Jobs do not repair partial credentials.
- Changing resource names does not migrate data. Uninstall leaves the generated Secret and external accounts and data behind. Verify backups and rehearse transfer before removing resources from an older release.

## API-only services

Set `gateway.routes.apiOnly: true` and `gateway.routes.api.component` to the API component name. Omit `gateway.routes.ui` and `gateway.media`. The only application route is `/<app>/api`. Its backend receives `/api`. Requests still pass through shared authentication and the release's users-group check. Launching from Authentik establishes an outpost session before opening the API because anonymous API calls receive an error instead of an interactive redirect. With database and media provisioning disabled, the chart gives the app no outbound network access.

## Deploy a protected application

Use a trusted Home Platform checkout with the local `helm/application` chart matching the installed platform. The [managed gateway](runbooks/tailscale-access.md#managed-setup) and reconciler must be ready. Run as a trusted operator with Helm, kubectl, Python 3 and the intended kubeconfig. The default is `/etc/rancher/k3s/k3s.yaml`.

Use `--app NAME` to select the release, namespace and sibling `../NAME/platform-values.yaml`. Without it, setup prompts for the application name. Use `--values FILE` for another location and `--overrides FILE` for reviewed settings such as image digests. Repeat overrides on each deploy or registration because the script resets release inputs. When registry access is enabled, setup reuses a valid application Secret or prompts for separate GHCR read credentials. The platform pull Secret stays in its own namespace. Existing `APP_NAME`, `APP_VALUES_FILE` and `APP_OVERRIDES_FILE` environment variables remain supported; command-line inputs take precedence.

The script reads the host from `platform/platform-authentik-portal` and pins `gateway.origin` to that HTTPS origin for both stages. Application releases create no additional Tailscale endpoints. The slug is the release name unless `nameOverride` is set. Keep it unique and immutable. Paths belonging to the portal and other platform services are reserved.

| Request for the example release | Access |
| --- | --- |
| `/example-app/` | Shared sign-in and `example-app-users` membership |
| `/example-app/api/` | Same checks, then backend authorization |
| `/signed-media/example-app/` | Short-lived Silo signature after the app checks access |

Serve assets under the app prefix and use app-specific cookie paths. The chart strips the UI prefix for the workloads. Use the following key mappings in your application's values to populate the runtime ConfigMap. Replace the example keys with the variable names your application reads. Omit optional logout and public endpoint mappings if the app has no such settings. Keep the internal Silo endpoint in the app configuration.

```yaml
gateway:
  originConfigKey: PUBLIC_ORIGIN
  logoutUrlConfigKey: LOGOUT_URL
  media:
    endpointKey: S3_ENDPOINT
    prefixKey: MEDIA_PREFIX
    publicEndpointsConfigKey: MEDIA_PUBLIC_ENDPOINTS
```

The chart supplies the shared origin, the outpost sign-out URL and the app's signed-media prefix. It rolls the workloads when rendered configuration changes. Explicitly override any unmapped URLs. The [migration procedure](../helm/home-platform/AUTHORIZATION.md#migrate-from-per-application-providers) applies to existing per-app providers.

For a first deployment, register with routes closed and inspect the shared provider, outpost assignment and app-specific users-group binding.

```bash
scripts/setup-application.sh register --app example-app --overrides /path/to/reviewed-values.yaml
```

Check membership, nonmember denial, MFA and recovery before asserting approval. Activation reuses the registered values and verifies evidence for the preceding Helm revision.

```bash
scripts/setup-application.sh activate --app example-app --verify-access
```

For guided setup, run `scripts/setup-application.sh` in a terminal. It installs the registration with routes closed, then asks the operator to verify membership, nonmember denial, MFA, recovery and outpost assignment before activating routes. Declining or running without a terminal leaves routes closed and returns an error.

For an already verified configuration, run both stages in one invocation. A failed first stage stops deployment. Without the acknowledgment, a new deployment stops after registration.

```bash
scripts/setup-application.sh --app example-app --verify-access
```

Routine reruns preserve active routes and check the previous evidence. For the migration from the single-slot verifier, a changed blueprint or reviewed recovery from a failed release, schedule downtime and run `scripts/setup-application.sh register --app example-app --allow-route-downtime`, then recheck and activate. Inspect failed hooks and any retained [outpost lock](../helm/home-platform/AUTHORIZATION.md#outpost-lock) first. A failed post-upgrade hook can leave routes active. Confirm one app cannot use another app's group membership, check signed media, and test direct service denial after each change.
