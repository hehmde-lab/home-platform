# Authentik and the shared gateway

The gateway starts disabled. A platform administrator installs the shared controls. Each app defines its registration and protected routes through the [application chart](https://github.com/hehmde-lab/home-platform/blob/main/docs/application-chart.md). Each application release owns a protected registration and a unique path on the platform's HTTPS origin.

Use this reference with [private access](https://github.com/hehmde-lab/home-platform/blob/main/docs/runbooks/tailscale-access.md), [onboarding](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md) and [security](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/security.md). Keep credentials out of Git, Helm values and command arguments.

## 1. Initialize identity

Managed setup enables `identity.authentik.enabled` and `identity.authentik.bootstrap.automated`, then supplies the future HTTPS origin as `identity.authentik.baseUrl`. Keep `authorization.enabled` false until isolation and identity checks pass. A new origin needs a reviewed upgrade.

The database Job creates the Authentik role and database on the shared PostgreSQL service. The [bootstrap Job](files/authentik-bootstrap.py) checks admission protection, prepares `platform-authentik` credentials, waits for the initial `akadmin` account and records its UID in the retained immutable `platform-bootstrap` ConfigMap. It initializes the embedded outpost host only when blank or already matching. Reruns check the existing active UID, preserve credentials and leave the outpost host unchanged.

- Use an administrator-only port-forward to `service/platform-authentik` on port 9000 for initial access. Protect the initial password in `platform-authentik` and verify the selected administrator, MFA enrollment and recovery. Worker bootstrap values apply at initialization only.
- The platform blueprint requires TOTP setup on the default MFA validation stage. Verify that the active login flow uses it. For email, configure `identity.authentik.smtp` with implicit TLS and store `smtp-password` in the identity Secret.
- For direct Helm setup, follow [administrator identity](https://github.com/hehmde-lab/home-platform/blob/main/docs/platform-chart.md#administrator-identity). Connected Helm discovers the Kubernetes API Service and endpoints for bootstrap and reconciliation egress policies. Review these after control-plane changes.
- Recover PostgreSQL, the Authentik and reconciler Secrets, the administrator UID and app copies together. A new installation can assign different UIDs. Never replace a missing Secret or UID to bypass a mismatch. A standalone identity ConfigMap requires a rehearsed ownership transfer.

## Shared sign-in and application access

Managed setup enables `identity.authentik.sharedGatewayProvider`. Direct Helm installations must enable it before registration. The worker imports `platform-gateway.yaml` with a single `forward_single` proxy named `platform-shared-forward-auth` and an Authentik application named `platform-shared-gateway`. Its external host is the platform origin. Verify its default flows, MFA and embedded outpost assignment. The first automatic hook can add this provider under the shared lock. Keep sign-in independent of any one app's membership.

Each protected release supplies its own providerless Authentik application with a launch URL and binding to `<slug>-users`. For both UI and API, Traefik clears incoming identity, authenticates with the outpost and sends the trusted UID and groups to the app's Nginx access listener on port 8081. Only a valid UID and an exact, case-sensitive users-group match yield HTTP 204. The separate error listener cannot approve access. Keep the standard outpost headers and prohibit `|` in group names because it separates group entries. Check active sessions after membership changes and invalidate stale sessions.

All paths share a browser origin. Host only mutually trusted frontends. JavaScript running on one path can make same-origin requests with the viewer's permissions. Protect against script injection, limit service-worker scope and keep untrusted active content out of app responses. Signed media uses an independent prefix, browser sandbox headers and Silo signatures. Test member, nonmember, anonymous and forged-header requests to both app routes, including a user who belongs only to another application.

## 2. Protect the gateway and registration

Use a trusted `system:masters` context. Restrict changes to admission policies, bindings, RBAC, privileged workloads, impersonation, protected labels and Secrets. The Authentik worker imports blueprints with platform-wide privileges.

1. Review existing routes and ownership. Stage `authorization.tailscale.enabled`, `httpsIngress` and `isolationManaged` with publication disabled. The chart changes the K3s Traefik Service to ClusterIP and allows the named `web` port from labeled Tailscale proxy Pods. This may interrupt existing LAN routes.
2. Verify the actual Service has no external IP or NodePorts. Confirm the proxy label, inspect additive policies and test access from the proxy, an unrelated Pod and another LAN client. Only the proxy should succeed. Verify admission enforcement and set `isolationAcknowledged` only after testing.
3. Enable `identity.authentik.applicationRegistrationGuardEnabled` first. Verify the platform-owned admission policy and binding enforce `Fail` and `Deny`. In a separate upgrade, enable `applicationRegistrationSlotEnabled` and wait for the updated worker. The first protected mount rejects a pre-existing slot.
4. Keep external access closed while the app installs `gateway.registration.enabled` with `gateway.routesEnabled` false. The release owns its ConfigMap and five admission guards for network, workloads, Pod creation, Pod connections and credentials. The worker projects only `application.yaml` from each registration. A closed-stage ingress policy selects the application Pods. Check for other policies granting additive access.

### Allocation and upgrades

The platform projects eight optional files by default. Increase `identity.authentik.registrationCapacity` and wait for the worker rollout before adding more. Kubernetes projected volumes need explicit sources, so the platform reserves numbered names without knowing any app names. The original ConfigMap `platform/platform-application-registration` and file `custom/application-registered.yaml` remain slot zero. Slot 1 uses `platform-application-registration-1` and `custom/application-registered-1.yaml`. The hook Job, evidence and media resources use the same suffix. Hooks share the sign-in provider, outpost writer lock, scoped reconciler identity and code.

The application chart looks up ConfigMaps in `platform`, reuses the slot owned by its Helm release and namespace, or selects the first free slot. Deploy one release at a time. If another install wins the same slot, inspect the failed release and rerun after the other hook finishes. Never adopt a different release's ConfigMap. Before retiring an app, close its routes, preserve network isolation and retire only its registration, Authentik application and membership bindings. Keep the shared sign-in provider attached. Check for stale groups, sessions and grants before reusing a slug.

Managed setup detects the legacy guard and preserves its original mount while upgrading admission. For a manual upgrade only, set `identity.authentik.registrationGuardUpgrade=true` for the transition from the fixed guard, then set it back to false on the next upgrade. Keep guard and mount enabled throughout. The new verifier changes the evidence digest. Repeat the closed stage for existing applications before activation.

### Migrate from per-application providers

Schedule downtime, back up identity state and keep an independent administrator recovery path. A fresh installation skips this migration.

1. With the existing releases, withdraw shared publication and all app routes, including extra Tailscale endpoints. Verify denial. Keep admission guards active and enforce an independent deny-ingress policy before changing registration ownership.
2. Retire old registration blueprints through their owning releases. The old application chart can disable `gateway.routes.enabled`, `gateway.automaticReconciliation` and `gateway.registration.enabled` together. This can also remove its five guards, so install equivalent temporary protections first. Preserve workloads, credentials and storage. Confirm that no old registration ConfigMaps remain and that the worker has dropped their files.
3. Under the [outpost lock](#outpost-lock), retire only the previous per-app provider assignments. Detach the old providers from the Authentik applications and retire providers claiming the portal host. Preserve users and groups. Verify that old blueprints cannot recreate them. Removing a ConfigMap alone does not retire Authentik objects.
4. For a previously enabled gateway run `sudo env HOME_PLATFORM_SHARED_PROVIDER_MIGRATION_READY=true bash scripts/setup-home-platform.sh`. This acknowledges reviewed retirement. The script refuses legacy slots or an active published gateway. Verify the new shared provider, then follow [managed setup](../../docs/runbooks/tailscale-access.md#managed-setup) and [register each application](../../docs/application-chart.md#deploy-a-protected-application) with routes closed. Recheck bindings and remove temporary protections only after the replacements are effective. Publish after testing.

## 3. Verify the registration and activate routes

Confirm Authentik has imported the exact registration, including the expected launch path and single enabled users-group binding. Verify the shared proxy provider, origin and flows separately. Verify the embedded outpost assignment, actual membership, MFA and administrator recovery. The app's admins group alone does not satisfy the users-group binding.

**Manual verification.** Manage the shared provider list under the lock below. Set `gateway.acknowledgedBlueprintSha256` to the SHA-256 of the exact verified `application.yaml` bytes. Helm checks both the live and requested content against it.

**Shared portal.** After checking the identity policy, set `identity.authentik.policyConfigured`. Verify existing protected workloads are absent or have replacement guards before setting `authorization.applicationOwnedGateway` and `authorization.applicationOwnedGatewayMigrationAcknowledged`. Enable `authorization.enabled` with `domain` and `authHost` equal to the actual Tailscale hostname. The Authentik origin must match. Keep `authorization.tailscale.publishIngress` false while testing internally.

**Automatic verification.** The platform reconciler requires the protected app-owned gateway and registration guard. For a fresh installation, complete the initial manual checks before enabling that gateway. When the shared controls exist, confirm the permissions and locking requirements below and enable `identity.authentik.reconciler.enabled`.

1. Install or upgrade the app with `gateway.automaticReconciliation` and registration enabled, routes closed. The post-install or post-upgrade Job verifies import and policy structure, adds the shared provider if missing without dropping other assignments, then records protected evidence.
2. On the next upgrade keep the chart, release, origin, registration and image digests unchanged. Activation requires verified evidence for the immediately preceding revision, matching slot UID and resource version, code hash, blueprint hash, provider and outpost.

**Activate.** In either mode, set `gateway.policyConfigured` and `gateway.routesEnabled` only after human checks. Activation validates the live portal, app and platform guards, ownership and expected Traefik isolation. Check the [declared component paths](../../docs/application-chart.md#protected-component-paths) and portal entry. Test access and denial on each path, forged identity headers, direct network bypass, unlisted components and any unsigned object requests before publishing the shared ingress. Repeat externally after publication.

## Upgrading the gateway reconciler

1. Prepare the updated scripts, both reviewed chart versions and the [route list](../../docs/application-chart.md#protected-component-paths) for each application. Schedule downtime for each active app. Keep the release, namespace, slug and data intact. Serialize deployments across the gateway so two registrations cannot claim the same base path concurrently.
2. Check installed clients and active routes before upgrading. Close any existing separate mobile routes using the compatible application setup script with registration and route downtime. Confirm withdrawal externally. Upgrade Home Platform through `scripts/setup-home-platform.sh` to install the reviewed verifier and wait for the private listener. Existing browser routes remain in place. Older application charts pin a different verifier and cannot reconcile after the upgrade. The new chart requires the new verifier even when the launch address stays the same.
3. Register each application with the new chart and reviewed release inputs. For active routes use `scripts/setup-application.sh register --app NAME --allow-route-downtime` with the release arguments. Setup reads the old activation flag to guard the transition, then resets values. The registration includes a digest of the resolved routes. The verifier checks the exact public launch URL independently of the slug.
4. Verify the imported application, outpost, users group and network isolation. Run `scripts/setup-application.sh activate --app NAME`. Check the new routes and confirm retired addresses no longer reach the application. Repeat registration and verification after changing the base path, routes or verifier.

## Mobile token validation

The [application chart](../../docs/application-chart.md#android-access) requires the Traefik v3 CRD provider and the reviewed listener, network policy and reconciler. Both setup scripts check the chart's shared API capability. Use the closed registration and activation sequence above for a route migration. Keep mobile disabled for the initial browser rollout. If an upgrade stops, check for old Ingress objects and competing IngressRoute rules before activation. Verify that a bearer never reaches cookie authentication and the retired prefix never serves a UI.

Authentik 2026.8.5 evaluates the scope mapping with the token owner on issuance and refresh. The mapping reads direct groups and public client registrations. Compare `platform_uid` and hashed `sub` with the browser UID. Check the UTF-8 name, the exact client, the active account flag, the signed app catalog and the app-specific users and admins groups. An admin still needs users membership. Verify that removing either group or the Authentik client registration removes the corresponding access on refresh, even without a browser session. A disabled user must lose access. Test a same-client ID token and a refresh token for rejection. Keep tokens and authorization codes out of logs.

Access tokens last at most five minutes with no clock leeway. The 180-day refresh grant rotates on each renewal. An issued JWT may retain a removed privilege until expiry, even after revoking the refresh grant. If fresh claims cannot be verified on renewal, keep bearer access closed.

One private ForwardAuth request verifies the RS256 signature, application issuer, audience, authorized party, access-only claims, scopes, time bounds and signed membership. With cached keys there is no Authentik request. Keys expire after one hour per issuer. The listener limits refresh attempts to one per 30 seconds, so a new key may require a retry after rollover. Unavailable required keys fail closed. For an emergency key withdrawal, close bearer access for affected apps, replace the compromised key in Authentik, verify the published key set and restart the shared listener to clear every process cache. Confirm that old tokens fail before reopening through application setup. Keep data and compatible backends in place during recovery.

## Reconciler privileges and recovery

The [bootstrap code](files/authentik-reconciler-bootstrap.py) creates a non-superuser service account with a non-expiring API token in `platform/platform-authentik-reconciler`, key `token`. Creating the credential does not enable the reconciliation Job.

- The account has global view rights for blueprint instances, applications, groups, proxy providers, flows and policy bindings. To verify [Android access](../../docs/application-chart.md#android-access), bootstrap extends the exact legacy grant set with OAuth2 provider, scope mapping, expression policy and certificate metadata reads. It grants no private key access. Restrict the reconciler token because these views include configuration and policy code. It can view and change only the embedded outpost among outpost objects. Verify complete binding visibility independently. The API cannot prove it sees every binding.
- The [reconciler](files/authentik_gateway.py) connects to Authentik over internal HTTP and to Kubernetes over TLS. Require network isolation. Review the pinned Authentik version's import hashes and provider-list behavior before upgrades.
- For rotation, stop all writers and confirm no requests are in flight. Update the managed token and Secret to the same new value securely, rerun bootstrap and verify reconciliation. Bootstrap refuses mismatched ownership, credentials and permissions. It can recreate a missing token Secret from the matching managed identity only.

### Outpost lock

Every UI, API and Job writer must atomically create and hold `platform/platform-authentik-outpost-writer-lock` before editing the shared provider list. Checking for absence alone allows a race. Preserve other providers, verify the final list and release the ConfigMap lock using its UID and resource version. The lock works only when all writers cooperate.

After a crash or uncertain update, stop the old writer, rule out pending requests and inspect the full provider list. Only then may an administrator deliberately remove the stale lock. Never expire or steal it automatically.

### Failure and rollback

- Evidence is a point-in-time record. A failed later hook can leave active routes in place. Close publication if access is uncertain. After a skipped or failed hook, inspect `helm get hooks` for the current revision and resolve any retained lock. Rerun only a reviewed hook in the trusted context or repeat registration and verification with routes closed.
- A chart change that alters the verifier or evidence format requires new verification and can interrupt access. Keep the two chart versions compatible. Rehearse ownership transfers before removing an old route or guard. Do not use chart-wide adoption.
- The protected slot excludes inline `applicationBlueprint` and external `applicationBlueprintConfigMap`. For existing deployments review imported objects before removing either. Inline content is literal, non-secret and limited to 900000 bytes. External keys must avoid platform blueprint names.
- To reverse isolation, withdraw application routes and the shared gateway Ingress and confirm protected routes are unreachable first. The Traefik HelmChartConfig, ProxyClass and NetworkPolicy carry retention annotations. Remove them deliberately only after reviewing the consequences for LAN exposure. Verify K3s reconciles the intended Service.
