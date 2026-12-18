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

## Scheduled components

A component with `cronJob` creates one [Kubernetes CronJob](https://kubernetes.io/docs/concepts/workloads/controllers/cron-jobs/). Its image runs a batch once and exits. The chart gives it the same image, registry, Pod security, resource and `config.uses` conventions as an ordinary component. It has no Service, HTTP port or gateway route.

```yaml
components:
  summary:
    cronJob:
      schedule: "0 3 * * *"
      timeZone: Etc/UTC
      startingDeadlineSeconds: 900
      activeDeadlineSeconds: 3600
      backoffLimit: 0
    config:
      uses: [database]
    resources:
      requests: { cpu: 100m, memory: 128Mi }
      limits: { cpu: "1", memory: 512Mi }
infrastructure:
  database: { enabled: true, username: example_user }
```

Supply a five-field numeric cron expression and an IANA time zone. Keep `<release>-<component>` within 52 characters. Omit replicas, Services, probes and routes for this component. Each run uses `restartPolicy: Never`. The chart defaults `concurrencyPolicy` to `Forbid` and also supports `Allow` and `Replace`. The two deadlines and retry limit are optional. Here Kubernetes can start a missed 03:00 UTC run up to 15 minutes late, limits each Job to one hour and allows no retries. Make work idempotent because the scheduler can miss or duplicate a start.

The presence of `cronJob` selects the workload type. Omit `config` if the job needs no platform services or settings. Before rollout, render the selected chart version and verify the CronJob and image digest. Older charts may ignore `cronJob` and create a continuously restarting Deployment. Configuration changes apply to future Jobs. Check for running Jobs before changing the schedule or rolling back.

### Optional manual runs

For a registered application, set `components.summary.cronJob.allowManualRun: true` to allow one-off runs from [Atlas](../../docs/platform-chart.md#manual-runs). The default is false. Use the [registration and activation procedure](../../docs/application-chart.md#register-and-activate) to change the approved list. During registration the chart installs admission policies. Activation verifies them, annotates the approved CronJobs and grants Atlas access through the `platform-atlas-runner` ServiceAccount in the platform namespace. Keep the worker safe to invoke at any time, including while a scheduled Job starts.

## Protected paths

List each public-facing component path under `gateway.routes`, for example `{ path: /reports, component: analytics, type: ui }`. Use `type: ui` for interactive sign-in or `type: api` for API errors. Both require authentication and app group membership. A component can serve several paths or stay internal. Set `gateway.basePath` once to override the default `/<slug>`. A single route defaults to `/`. Each optional `targetPath` replaces the route prefix at the component and defaults to `path`. See [routing, portal launch and migration](https://github.com/hehmde-lab/home-platform/blob/main/docs/application-chart.md#protected-component-paths).

### Shared application icon

Place `platform-icon.png` beside `platform-values.yaml`. Leave `gateway.icon` out of the application values to use this optional default. A missing default file keeps an application without an icon deployable. Use a small square PNG such as 96 × 96 pixels, at most 256 × 256 pixels and 32 KiB. Remove private metadata. Anyone who can reach the gateway can retrieve the image without signing in.

`scripts/setup-application.sh` resolves the icon during registration or deployment. A local path is relative to the primary values file, even if the setting comes from an override. For GitHub values, setup reads the icon from the same repository and commit as the values file. Activation reuses the registered image bytes.

To require a file, set `gateway.icon` explicitly, for example `./assets/reports.png`. Even an explicit `./platform-icon.png` must exist. Use at most 255 characters. Directory names and filename parts can contain ASCII letters, digits, hyphens and underscores. Use forward slashes between directories and a lowercase `.png` extension. Avoid symbolic links, absolute paths, parent directories and URLs.

The chart registers the icon URL with Authentik and places its same-origin path in the `home-platform.hehmde.dev/app-icon-path` annotation on component Deployments for Atlas. With routes active, the gateway serves the image at the exact path `<base>/.well-known/app-icon.png`. For a base path of `/reports`, the URL path is `/reports/.well-known/app-icon.png`. The chart handles the icon for API-only applications too.

To add or replace an icon, [register the application and activate its routes](https://github.com/hehmde-lab/home-platform/blob/main/docs/application-chart.md#deploy-a-protected-application) with the updated values and file. Schedule downtime for active routes. Set `gateway.icon: ""` to clear an existing dashboard icon and remove its route and annotation. Deleting the file alone leaves the Authentik icon field unmanaged.

**Direct Helm and legacy values.** Helm cannot read files beside an external values file. It treats the default path as a placeholder and rejects other unresolved paths. To supply an icon directly, omit `gateway.icon` and set `gateway.iconPng` to standard base64 on one line without a data URL prefix. An empty `gateway.iconPng` still clears the icon. Setup skips file discovery when this field is present and rejects explicit non-null values for both fields.

Verify the image on both the dashboard and Atlas. Check that an anonymous GET returns the expected PNG with `Content-Type: image/png` and `X-Content-Type-Options: nosniff`. Confirm that a POST cannot retrieve the image and that adjacent paths still require the normal application permissions.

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
