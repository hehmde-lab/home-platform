# Application chart conventions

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
