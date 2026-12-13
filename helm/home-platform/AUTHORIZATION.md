# Shared authorization gateway

The experimental gateway uses Authentik and is disabled by default. Shared infrastructure supplies identity, gateway isolation and generic enforcement. Application owners supply their identity registrations, routes, restricted credentials and gateway values. Platform administrators review and install those declarations. Do not store credentials in Helm values or Git.

Configure `identity.authentik.enabled` and the exact HTTPS gateway origin in `baseUrl`. The platform blueprint configures mandatory TOTP enrollment on the default authentication validation stage; it does not create applications, groups, providers, policy bindings or configure the embedded outpost. Optional non-secret `identity.authentik.applicationBlueprint` supplies a literal application blueprint (maximum 900000 bytes) in the platform blueprint ConfigMap. Alternatively, `identity.authentik.applicationBlueprintConfigMap` names an application-owned ConfigMap in the platform namespace, projected into the worker's custom blueprints directory alongside `platform-mfa.yaml`. These alternatives are mutually exclusive, and external ConfigMap keys must not collide with platform blueprint keys. Helm does not evaluate templates in the inline content; ConfigMap size limits still apply. Create the ConfigMap before enabling the mount and verify import and worker readiness. Restart the worker after updates when needed. Privileged operators must maintain the outpost provider list as an aggregate across all applications; an individual application must not replace it. Before enabling routes, verify the provider, binding, outpost assignment, MFA enrollment and recovery. `identity.authentik.policyConfigured` is an explicit operator acknowledgment, not a policy verification.

For the app-owned gateway model, set `authorization.applicationOwnedGateway=true`
and explicitly acknowledge that any existing protected workloads are absent or have
independent guards before the platform release removes legacy application resources.
Install `identity.authentik.applicationRegistrationGuardEnabled=true` first. Only after
its platform-admin-only Fail/Deny admission policy is active, enable
`identity.authentik.applicationRegistrationSlotEnabled=true`. The chart refuses to
mount a preexisting registration slot during first enablement. The fixed slot is
optional and limited to one application release; it projects only `application.yaml`.
An application chart installed by a platform administrator owns that ConfigMap and its
application routes and guards. The shared platform retains Authentik, the portal,
Tailscale isolation and cluster-wide routing guard. Existing inline/external blueprint
options are mutually exclusive with the slot. Generic protection of the platform
namespace and global privileged-pod policy remain platform owned.

Registration, verification and route activation are distinct stages. The application
release initially installs with routes disabled. The operator command can verify the
applied blueprint and its structural policy, then add its provider to the shared
outpost as described below. Administrators still manage membership, MFA and recovery.
To activate routes, the application chart checks installed guard policies, bindings,
slot ownership, worker rollout/mount and Tailscale gateway isolation, and requires an
acknowledgment bound to the current blueprint SHA-256. Authentik blueprint discovery
and Kubernetes projected-volume updates are asynchronous; rendering is not an import
check. Neither the chart nor the command continuously verifies authorization state.

The new mode currently assumes the standard `kube-system` Traefik labels and one
application. Existing installations with workloads need a separate protected ownership
transition; do not remove their namespace guards before replacement guards are active.
The installed old release can delete routes and other resources when ownership changes.
Helm metadata is not authorization: reserve changes to admission policies, protected
ConfigMaps, platform workloads and privileged roles through Kubernetes RBAC. Trust only
platform administrators with ability to modify the registration slot, because imported
blueprints have platform-wide Authentik privileges.

`scripts/application-gateway-deploy.py` is an operator entry point for
this sequence. It requires Python 3.12 or newer with PyYAML, Git, Helm and kubectl;
an explicit kubeconfig and context; a trusted `system:masters` identity; the
application namespace and any needed image-pull Secrets; and a bootstrapped shared
platform with Authentik and verified Tailscale isolation. It archives both charts
from an explicit full Git commit, keeping uncommitted checkout changes out of a
deployment. It supplies the single application values file only to the application
chart. Supply every component image digest, the exact gateway origin, and only
non-secret application configuration overrides. Before changing the platform, it
checks that the effective image-pull Secret references exist in the application and
provisioning namespaces, that enabled provisioning administrator Secrets exist,
and that any required platform administrator ConfigMap is immutable and populated.
These checks return resource names only; they do not validate Secret contents, registry
access, or credentials. An offline Helm render also checks application configuration
before any platform upgrade; registration and bootstrap lookups are checked later
against the live cluster.

The command can install the guard and slot on an otherwise prepared platform, or
resume after either step. Explicit `--enable-shared-gateway` is required to enable
a currently disabled but already isolated shared gateway; an installed platform
chart version mismatch requires `--allow-platform-chart-change` after review. It
refuses old platform-owned application resources, which require a separate reviewed
migration. It stops if a release is failed or pending, a guard is altered, or the
slot belongs to another release. It waits for Authentik 2026.8.5 to report successful
application of the exact projected blueprint (SHA-512), verifies the application,
provider, expected flows and exclusive enabled users-group binding, then adds the
provider to the embedded outpost and verifies the resulting provider set. It enables
routes with a SHA-256 acknowledgment of the same live blueprint. An already active route keeps
its previous acknowledgment and Helm rejects a changed blueprint; the command does
not disable it during an ordinary image update. Its guard checks compare Kubernetes
policy and binding definitions; they do not prove admission propagation, RBAC or
network enforcement. A failed Helm operation can leave a partial release; inspect
and recover it before retrying.

Create a dedicated, active non-superuser Authentik service account and API token;
the embedded outpost's own token is read-only. Store the API token in a private local
file, outside Git, and pass only its path with `--authentik-token-file`. On Unix the
file must be regular and accessible only to its owner; on Windows the administrator
must restrict and verify the file owner and ACL because the command does not check them.
The command reads the token into memory and uses a temporary
loopback-only Kubernetes port forward; it does not place the token in Helm values,
command arguments, or logs. Rotate and revoke it through Authentik and update the
protected file when needed.

Give that account read access to the needed blueprint instances, applications,
proxy providers, flows and groups, and **global read access to policy bindings** so
the API does not hide an additional allowing binding. Grant view and change access
only to the embedded outpost object for writes. An isolated 2026.8.5 AMD64 test
used global view permissions for `authentik_blueprints.view_blueprintinstance`,
`authentik_core.view_application`, `authentik_core.view_group`,
`authentik_providers_proxy.view_proxyprovider`, `authentik_flows.view_flow`, and
`authentik_policies.view_policybinding`, plus object-scoped
`authentik_outposts.view_outpost` and `authentik_outposts.change_outpost` for the
embedded outpost. It successfully reconciled that outpost and was denied a change
to a different outpost. Recheck those grants and visibility on the target instance;
the API cannot prove complete binding visibility, so an administrator must establish
it and pass `--confirm-complete-policy-visibility`. The API check does not prove
membership, human MFA enrollment or recovery, or real allowed/denied requests.

All processes and administrators that modify the embedded outpost's provider list
must use the same fixed Kubernetes ConfigMap lock
`platform/platform-authentik-outpost-writer-lock`. Pass
`--acknowledge-exclusive-writer` only after establishing this rule. The command
atomically creates the lock, reads and extends the list, verifies the result, then
deletes the lock with UID and resource-version preconditions. Manual UI/API writers
must likewise atomically acquire and hold this lock for their entire update; merely
checking that it is absent is not sufficient. Writers that ignore the lock are not
blocked and can race. A crash or uncertain PATCH intentionally leaves the lock in
place: first verify the old writer and any in-flight request have stopped, inspect
the outpost's complete provider list, then have a platform administrator remove the
stale lock deliberately before retrying. Never automatically steal or expire it.

The exact import-hash and outpost-list behavior are based on the pinned 2026.8.5
[blueprint task](https://raw.githubusercontent.com/goauthentik/authentik/version/2026.8.5/authentik/blueprints/v1/tasks.py)
and [outpost API](https://raw.githubusercontent.com/goauthentik/authentik/version/2026.8.5/authentik/outposts/api/outposts.py)
sources. Recheck and test these assumptions before changing the Authentik version.

The in-cluster reconciliation Job uses two application Helm operations. First, a
platform administrator enables the shared registration guard and slot, sets
`identity.authentik.reconciler.enabled=true` in the platform release, and creates
the namespace-local Secret `platform/platform-authentik-reconciler` with key `token`
containing the scoped service-account API token. Enabling reconciliation affirms
complete policy-binding visibility and the exclusive-writer agreement below. The
administrator then installs or upgrades the application with
`gateway.automaticReconciliation=true` and `gateway.routes.enabled=false`. The
post-install or post-upgrade Job verifies the registration and records protected
evidence. A second upgrade sets `gateway.routes.enabled=true` and explicitly confirms
`gateway.policyConfigured=true` after the administrator has checked membership,
MFA and recovery. It verifies the evidence for the immediately preceding Helm
revision before creating routes. Supply the same application values and image
digests on both operations; never put credentials in Helm values.

The reconciler is packaged as one chart-owned Python file. Evidence from an older
two-file reconciler has a different schema and cannot authorize the new code. During
that upgrade, review the platform and application charts together and repeat the
registration and verification stage before activating routes. An already active
application may require a planned route interruption while that stage runs.

Evidence describes the state at verification time; it cannot detect later Authentik
changes or writers that do not honor the lock. Active routes remain in place if a
later verification Job fails. A skipped hook, failed revision or rollback can leave
evidence stale and block a later upgrade. After checking the saved hook, confirming
that no writer or in-flight request remains and resolving any retained lock, a platform
administrator can rerun the saved hook for the current release revision. For example,
review `helm get hooks RELEASE -n NAMESPACE`, then pipe that reviewed manifest to
`kubectl create -f -` using the same trusted cluster administrator context and wait
for the `platform/platform-authentik-reconcile` Job to complete. Do not rerun an
unreviewed hook or clear a lock while a writer may still be running.

The Job reads the scoped Authentik token from a mounted Secret and reaches Authentik's
internal Service over HTTP. The token and API requests therefore require a trusted
cluster network and appropriate network isolation; this connection is not encrypted
in transit. Kubernetes API requests use TLS and the projected service-account CA.
The transport does not itself enforce the outpost exclusive-writer agreement.

The Tailscale HTTPS mode depends on the configured proxy, Traefik ingress isolation and admission protections. Verify NetworkPolicy enforcement and RBAC in the actual cluster, reject forged identity headers, and test direct Pod, Service and LAN bypass attempts. Tailnet access is not application authorization. No Funnel is configured by this chart.

## Bootstrap and administrator recovery

PostgreSQL's local data directory must have UID/GID 999 ownership; the setup script prepares a missing directory without changing an existing one. `scripts/setup-home-platform.sh` initializes Authentik through Helm, prompting for a gateway name or accepting `HOME_PLATFORM_GATEWAY_NAME`; it discovers the tailnet suffix and preserves existing identity configuration. It does not enable the gateway. For a direct Helm installation, first verify the release's effective `authorization.enabled` is false. Supply the exact future HTTPS origin, enable `identity.authentik.enabled` and, if using the Job, `identity.authentik.bootstrap.automated`, then upgrade while preserving the existing values and wait for Jobs. A configured origin does not prove Tailscale, TLS or access policies work.

The automated Job generates the Authentik/PostgreSQL credentials in `platform-authentik`, initializes `akadmin`, and records its immutable Authentik UID as platform administrator. It checks admission guards first, reuses existing credentials and identity, and refuses to replace missing credentials when a platform identity already exists. A partially initialized database with mismatched credentials must be recovered deliberately; the provisioning Job does not replace its password. On initial bootstrap the Job sets the embedded outpost host only if blank or already matching the configured origin, preserving other outpost settings; reruns do not rewrite existing identity installations. Review a conflicting or incorrect host through the Authentik administration interface.

Restrict access to the Secret and initial administrator password, enable Kubernetes Secret encryption, and back up and test recovery of the Authentik Secret, immutable platform identity and PostgreSQL data together. Recreating Authentik may change user identifiers. After initialization, verify the administrator's UID and supply it as `platformBootstrap.administratorSubject` in operator-controlled values. The chart validates the format, not the selected person, and creates a retained immutable `platform-bootstrap` ConfigMap; it rejects changing or removing an existing subject and does not automatically adopt a preexisting standalone ConfigMap. Applications can receive immutable namespace-local copies. Changing or recovering this identity requires a tested administrator-led procedure covering the source, replicas and application ownership; do not silently regenerate it. Restrict Secret reads, policy and RBAC changes, impersonation, privileged identities, and workload creation and exec using Kubernetes RBAC; admission alone does not prevent workload replacement.

The bootstrap Job permits egress to DNS, PostgreSQL and the Kubernetes API. Connected Helm discovers API Service and endpoint addresses; offline rendering requires explicit `identity.authentik.bootstrap.apiEndpoints` entries containing `address` and `port`. Re-render after control-plane endpoint changes. To initialize without gateway exposure, leave `authorization.enabled` false and use an administrator-only port-forward to `service/platform-authentik` port 9000. If email is needed, configure `identity.authentik.smtp` for implicit TLS and put `smtp-password` in the existing Authentik Secret. Verify enrollment, MFA and administrator recovery before exposing any routes.

## Stage and reverse Tailscale isolation

On the supported K3s topology, `authorization.tailscale.enabled`, `authorization.tailscale.httpsIngress` and `authorization.tailscale.isolationManaged` can be enabled while `authorization.enabled` remains false. This stages the ProxyGroup and labeled ProxyClass without an Ingress, changes the Traefik Service to ClusterIP and restricts access to its named `web` port to the labeled Tailscale proxy pods. Review existing HelmChartConfig ownership and additive NetworkPolicies first; Helm does not automatically adopt unrelated configuration. The shared Traefik change can interrupt existing LAN routes, so review the release diff and rehearse recovery before upgrading.

Confirm K3s applied the override, Traefik has no external IP or NodePorts, the proxy pods have the expected label, and no other policy broadens ingress. Test previously exposed addresses from another LAN client and the Traefik Service from an unrelated pod; both must fail. Test the Service from the actual proxy pod network namespace with a restricted ephemeral diagnostic container and then replace that pod to remove it. Verify CNI and firewall behavior; node root and identities able to alter workloads, labels, policies or RBAC remain trusted. Set `isolationAcknowledged` only after these checks pass.

Traefik HelmChartConfig, ProxyClass and NetworkPolicy are retained on uninstall or rollback to avoid silently reopening LAN access. To undo isolation, first disable and remove the gateway Ingress and verify no protected routes or Tailscale gateway remain reachable. Then deliberately remove the retained isolation resources and let K3s reconcile the previous Traefik configuration, verifying intended recovery access before restoring a LoadBalancer.

## Existing installations

These values and resource names differ from earlier application-specific releases. Removing an application ingress or network policy from a Helm release may delete it; changing the projected blueprint mount may restart the Authentik worker. Do not upgrade a live installation until application-owned values and blueprint have been prepared, reviewed and rendered with the exact existing release values, and a staged ownership and rollback plan is rehearsed. Check whether removing an Authentik blueprint deletes or changes previously managed objects in the pinned version; do not assume import or deletion behavior. Preserve other applications' outpost assignments and verify allowed and denied requests throughout. Back up and rehearse recovery of the Authentik database and Secrets together. Helm rendering does not verify actual cluster enforcement or recovery.

Removing a previous alternative gateway deletes its Helm-managed resources on upgrade. Export and back up its configuration and database, and rehearse the transition and rollback before upgrading. Remove obsolete `authorization.authelia`, `authorization.autheliaRules`, `authorization.redis`, `authorization.smtp` and `authorization.defaultRedirectPath` values, including stored values reused by Helm; the chart rejects them explicitly. It does not delete the old database or credentials.
