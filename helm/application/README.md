# Application chart conventions

Use one app-owned `platform-values.yaml`. See the [chart guide](https://github.com/hehmde-lab/agent-team/blob/main/docs/home-platform/application-chart.md), [worked example](https://github.com/hehmde-lab/agent-team/blob/main/docs/home-platform/runbooks/application-onboarding.md) and [defaults](values.yaml). The chart creates no components until configured.

## Names and defaults

`<app>` means `nameOverride` or the release name. Workload names always use `<release>-<component>`. Explicit component settings override `componentDefaults`, including zero replicas. A component security context takes precedence over `containerSecurityContext`.

| Opt-in setting | Derived value |
| --- | --- |
| `imageRepositoryRoot` | `<root>/<app>/<component>` unless the component supplies a repository. Use a lowercase registry and optional namespace without a URL scheme. Publication also checks the authorized destination. |
| `applicationConfig.enabled` | `<app>-platform-contract` unless `applicationConfig.name` is supplied. An unnamed `envFrom.configMapRef` selects this map. |
| `infrastructure.useNameConventions` | Infrastructure name `<app>`, release namespace, Secret `<app>-platform-secret` and ServiceAccount `<app>-provisioner`. An unnamed `env[].valueFrom.secretKeyRef` selects the restricted Secret. |
| Naming conventions with media enabled | Bucket `<app>-media` and a policy named after the effective bucket. Keep the quota explicit. |

Explicit names take precedence. Set the database name and username explicitly. Naming conventions do not enable either service. For each requested service choose a nonempty list of existing `clientComponents` or explicit `clientPodSelectors`. Verify actual network enforcement and restrict who can change labels.

`applicationConfig.mediaBucketKey` inserts the effective bucket into the chosen config key when media is enabled. Define that key only once. Avoid duplicate ConfigMap names and reserve `platform-bootstrap` for the operator.

## Registry access

`registryPullSecret.enabled: true` selects `ghcr-pull` by default. Set `registryPullSecret.name` for another name. Create and rotate the Secret separately in the app and platform namespaces. Helm only references it.

`imagePullSecrets` for workloads and `platform.imagePullSecrets` for provisioning override the convention independently. A null value inherits, an explicit list replaces and `[]` disables inheritance. Check previously saved lists when upgrading with reused values.

## Before changing an existing release

Compare rendered names, selectors, Secret references and storage identities. Keep explicit overrides for existing names. Rehearse ownership transfers and rollback before applying changes.

[Gateway registration](https://github.com/hehmde-lab/home-platform/blob/main/helm/home-platform/AUTHORIZATION.md) requires a protected platform slot and administrator access. Verify registration before activating routes. Keep credentials out of values.
