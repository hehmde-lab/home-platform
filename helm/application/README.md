# Application chart conventions

Use one app-owned `platform-values.yaml`. See the [chart guide](https://github.com/hehmde-lab/home-platform/blob/main/docs/application-chart.md), [worked example](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md) and [defaults](values.yaml). The chart creates no components until configured.

## Component configuration

```yaml
components:
  api:
    probes: spring
    config:
      uses: [database]
      env: { LOG_LEVEL: info }
  web:
    probes: web
infrastructure:
  database: { enabled: true, username: example_user }
```

Each component opts into its own groups through `config.uses`. Here only the API receives database credentials and appears in the PostgreSQL ingress policy. Omitting `config` gives the component no platform variables. Put additional non-secret scalar settings in `config.env`. Use Kubernetes `env[].valueFrom` for application-specific Secret references.

| Group | Variables |
| --- | --- |
| `database` | `POSTGRES_URL` (`postgresql://host:port/database`), `POSTGRES_USERNAME`, `POSTGRES_PASSWORD` |
| `media` | `SILO_ENDPOINT`, `SILO_BUCKET`, `SILO_ACCESS_KEY`, `SILO_SECRET_KEY` |
| `gateway` | `PUBLIC_ORIGIN`, `LOGOUT_URL` from the shared portal origin supplied by setup |
| `gateway` and `media` together, with `gateway.routes` | `MEDIA_PUBLIC_PATH_PREFIX` (`/signed-media/<app>`) and `MEDIA_PUBLIC_ENDPOINTS` (the portal origin) |
| `bootstrap` | `BOOTSTRAP_OWNER_SUBJECT` from the protected immutable administrator ConfigMap. Requires a connected administrator install. |

These names are reserved in `config.env`. The chart references individual keys in the app's restricted Secret and renders non-secret settings directly in the Pod template. Changes to these settings roll the affected Deployments. For signed media, request both `gateway` and `media` on the component issuing signed URLs. Registration and route activation remain separate operator actions.

## Protected paths

List each public-facing component path under `gateway.routes`, for example `{ path: /reports, component: analytics, type: ui }`. Use `type: ui` for interactive sign-in or `type: api` for API errors. Both require authentication and app group membership. A component can serve several paths or stay internal. Set `gateway.basePath` once to override the default `/<slug>`. A single route defaults to `/`. Each optional `targetPath` replaces the route prefix at the component and defaults to `path`. See [routing, portal launch and migration](https://github.com/hehmde-lab/home-platform/blob/main/docs/application-chart.md#protected-component-paths).

## Names and defaults

`<app>` means `nameOverride` or the release name. Workload names always use `<release>-<component>`. Explicit component settings override `componentDefaults`, including zero replicas. Component `securityContext` fields override matching `containerSecurityContext` fields and inherit the rest.

| Setting | Default |
| --- | --- |
| `componentDefaults` | One replica, Service port 80 and container port 8080. |
| `imageRepositoryRoot` | `ghcr.io/hehmde-lab` produces `ghcr.io/hehmde-lab/<app>/<component>:latest`. Supply a reviewed `image.digest` to pin each release. Explicit repositories override the convention. |
| `containerSecurityContext` | Sets `runAsNonRoot: true`, disables privilege escalation, drops all capabilities and uses the runtime default seccomp profile. The image supplies its own numeric UID. |
| `probes` | None. Select `spring` for Actuator readiness and liveness checks or `web` for HTTP checks at `/`. Explicit Kubernetes probes override their profile entries. |
| `infrastructure.useNameConventions` | Enabled. Infrastructure name `<app>`, release namespace, Secret `<app>-platform-secret` and ServiceAccount `<app>-provisioner`. An unnamed `env[].valueFrom.secretKeyRef` selects the restricted Secret. |
| Naming conventions with database enabled | Database name `<app>` with hyphens replaced by underscores. For example, `example-app` uses `example_app`. Keep the username explicit. |
| Naming conventions with media enabled | Bucket `<app>-media` and a policy named after the effective bucket. Keep the quota explicit. |

Explicit names take precedence. Enable each data service in `infrastructure`. When naming conventions are disabled, supply `database.name` for PostgreSQL. The chart derives allowed clients from `config.uses`. For services without any such declarations, supply either `clientComponents` or `clientPodSelectors`. Verify actual network enforcement and restrict who can change labels.

Existing values can still use `applicationConfig.enabled` and gateway key mappings. The ConfigMap defaults to `<app>-platform-contract` and an unnamed `envFrom.configMapRef` selects it. `applicationConfig.mediaBucketKey` inserts the effective bucket into the chosen config key when media is enabled. Avoid duplicate keys and reserve `platform-bootstrap` for the operator.

## Registry access

`registryPullSecret.enabled: true` selects `ghcr-pull` by default. Set `registryPullSecret.name` for another name. Create and rotate the Secret separately in the app and platform namespaces. Helm only references it.

`imagePullSecrets` for workloads and `platform.imagePullSecrets` for provisioning override the convention independently. A null value inherits, an explicit list replaces and `[]` disables inheritance. Check previously saved lists when upgrading with reused values.

## Before changing an existing release

Choose [non-root image digests](https://github.com/hehmde-lab/home-platform/blob/main/docs/images.md#application-images) before upgrading. The chart rejects `runAsUser: 0` when `runAsNonRoot` is enabled. Compare rendered names, selectors, Secret references and storage identities. Keep explicit overrides for existing names. Rehearse ownership transfers and rollback before applying changes.

[Gateway registration](https://github.com/hehmde-lab/home-platform/blob/main/helm/home-platform/AUTHORIZATION.md) requires a protected platform slot and administrator access. Verify registration before activating routes. Keep credentials out of values.
