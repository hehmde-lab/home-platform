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
| `registryPullSecret` | Opts into the `ghcr-pull` name. Create separate Secrets for workloads and provisioning in their respective namespaces. |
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

- **Shared gateway** — `gateway.registration.enabled` installs the app blueprint and admission guards. Keep `gateway.routes.enabled` false while verifying import, access policy and outpost assignment. The shared platform supports one registration slot. Activation requires live checks and a separate upgrade. See [gateway requirements](../helm/home-platform/AUTHORIZATION.md).
- **Standalone Tailscale** — `tailscaleIngress` targets one Service. Supply its name and port, the Ingress name, tags, hostname and matching MagicDNS FQDN. For a named entry in `configMaps`, `endpointKey` sets the HTTPS origin or `endpointListKey` appends it to an existing comma-separated list.
- **Traefik routes** — Enable each `routes` entry and its desired hosts. Set the path, Service, port, host and entrypoint. Prefix stripping defaults on and requires `middlewareName`. Put the Ingress and any TLS Secret in the target Service namespace.

For the shared gateway, use the platform’s HTTPS `.ts.net` origin without a port or path. The UI and API must be distinct components with the same container port. The default UI prefix is `/<app>` and the API sits under `/<app>/api`. The chart removes the UI prefix for both. The signed-media prefix must be separate and the configured media endpoint must equal the platform Silo service URL.

Standalone routes do not add Authentik protection. Never create a second path around a protected gateway.

## Install, upgrade and troubleshoot

Follow [onboarding](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md) for the reviewed OCI install and activation commands. For later upgrades, compare the intended release with the installed resources in both namespaces. Keep the same chart version and workload digests across a registration and activation pair. Wait for Jobs and workloads, then check member access, denial and signed media.

- Offline renders cannot verify registration, route activation or administrator lookup. Use a connected administrator context for those stages.
- An existing Secret must include all requested keys, the matching database username and an alphanumeric database password when applicable. Jobs do not repair partial credentials.
- Changing resource names does not migrate data. Uninstall leaves the generated Secret and external accounts and data behind. Verify backups and rehearse transfer before removing resources from an older release.
