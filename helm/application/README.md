# Application chart conventions

`registryPullSecret.enabled: true` opts workloads and provisioning Jobs into the
`ghcr-pull` Secret name; set `registryPullSecret.name` to change that convention.
Kubernetes Secrets are namespace-local: separately create and rotate the named Secrets
in the application and platform namespaces. The chart references names only and does
not copy credentials. `imagePullSecrets` and `platform.imagePullSecrets` independently
override the convention; use an explicit `[]` to disable it for either namespace, or
leave the value null to inherit. With the convention disabled both defaults remain empty.
When upgrading with reused Helm values, previously stored explicit lists, including
`[]`, still override the convention; inspect effective release values and deliberately
clear those overrides to inherit it. The legacy application gateway transformer does not pass these settings to the platform chart.

The app-owned gateway mode generates registration and routes from this chart's values;
it does not need a gateway transformer step. It requires staged platform-admin setup
and a separate route activation. With `gateway.automaticReconciliation=true`, the
platform-owned verifier checks Authentik import and reconciles the outpost; without
it, administrators perform those checks manually.
See `helm/home-platform/AUTHORIZATION.md` and the application gateway runbook for the
one-slot limitation, migration prerequisites and security boundaries.

Applications may set `componentDefaults` for values shared by their components. The
chart deep-merges each component over these defaults, including explicit zero values.
`containerSecurityContext` supplies a common context unless a component overrides it.
Set these explicitly; the chart does not infer application images or workload policies.

`infrastructure.useNameConventions: true` opts into the following defaults, using
`nameOverride` or, if absent, the Helm release name as `<app>`:

- infrastructure name `<app>` and namespace equal to the Helm release namespace;
- restricted Secret `<app>-platform-secret` and provisioner `<app>-provisioner`;
- media bucket `<app>-media` and policy with the bucket name, when media is enabled.

Explicit values override each default. Database name, username and media quota stay
explicit; changing an identifier creates or targets different persistent resources,
not a migration. Provisioning and access stay disabled unless explicitly enabled. When
conventions are enabled, a component environment `secretKeyRef` without a name uses
the restricted Secret; specify `name` to select another Secret. No secret values belong
in chart values.

With `imageRepositoryRoot`, components without an explicit `image.repository` use
`<root>/<app>/<component>`. The root is a lowercase registry and optional namespace,
without a URL scheme. Explicit component repositories override it. The publishing
workflow still requires each computed repository to match its authorized destination.

Enable `applicationConfig` to create `<app>-platform-contract` from its `data`; set
`applicationConfig.name` to retain a different existing name. An unnamed component
`envFrom.configMapRef` then references that ConfigMap. `mediaBucketKey` optionally
inserts the actual effective media bucket into the chosen data key. It requires media
to be enabled and rejects a duplicate key; override the bucket under infrastructure,
not by adding a second value to the ConfigMap. Duplicate ConfigMap names fail.

For either enabled service, specify either `clientPodSelectors` or `clientComponents`,
not both. Each `clientComponents` entry must name an existing component and becomes a
selector requiring both the application and component labels in the application
namespace. Empty, missing or unknown client lists fail closed. Review Kubernetes RBAC,
all additive NetworkPolicies and actual CNI enforcement before relying on these labels.

For an existing installation, compare rendered names, namespace, selectors, Secret
references and persistent identities with the installed release before opting in.
Do not rename databases, accounts, buckets, policies or Secrets as a side effect of
simplifying values; supply explicit overrides for any nonconforming existing names.
Rehearse Helm upgrades, ownership and rollback before applying.
