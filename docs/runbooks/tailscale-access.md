# Provide private access through Tailscale

The shared gateway accepts HTTPS on the tailnet. Tailscale controls who can
reach it. Authentik checks identity, MFA and application membership. Each app
still enforces its own permissions. Keep Funnel disabled.

## Prepare the operator

During [Debian setup](debian-bootstrap.md), the bootstrap script creates missing
`tag:k8s-operator` and `tag:k8s` ownership entries, enables MagicDNS and HTTPS,
and creates an OAuth client for the operator. If `tailscale/operator-oauth`
already exists, setup reuses it and skips these API changes. Verify the
settings in that case. Certificate transparency logs may reveal DNS names.

K3s manages the operator through a separate Helm release. Keep
`tailscaleOperator.enabled` on during platform upgrades. Removing its
`HelmChart` can uninstall the operator. Verify both rollout and registration
in the Tailscale console before continuing.

```bash
sudo k3s kubectl -n kube-system get helmchart tailscale-operator
sudo k3s kubectl -n tailscale rollout status deployment/operator --timeout=10m
```

Review the [tailnet policy](https://tailscale.com/docs/features/access-control/grants)
for TCP 443 to the gateway tag, normally `tag:k8s`. Check what else uses this
tag. Existing broad grants and ACLs remain effective. Test intended and denied
connections before narrowing any rules and preserve administrator access.

## Managed setup

Run each command separately on the server, after the corresponding checks below. These flags change the existing platform release. A normal rerun preserves settings, including publication.

1. Review the impact on LAN services, then run `sudo env HOME_PLATFORM_PREPARE_ISOLATION=true bash scripts/setup-home-platform.sh`. This switches Traefik to ClusterIP.
2. Verify isolation, MFA, administrator recovery, existing workload protection and [reconciler permissions](../../helm/home-platform/AUTHORIZATION.md). Run `sudo env HOME_PLATFORM_GATEWAY_READY=true bash scripts/setup-home-platform.sh` to enable the portal, admission controls and automatic reconciliation. First enablement leaves the portal unpublished.
3. Test the portal and isolation. Run `sudo env HOME_PLATFORM_PUBLISH_INGRESS=true bash scripts/setup-home-platform.sh` to publish it. Verify DNS and TLS before enabling [application routes](../application-chart.md#deploy-a-protected-application).

All applications share one Tailscale ingress. Withdrawing it affects every app and the portal. Close an individual app by repeating its registration stage with routes disabled. Keep the shared provider and proxy group in place. For existing per-app hosts, follow [provider migration](../../helm/home-platform/AUTHORIZATION.md#migrate-from-per-application-providers) first.

## Isolate Traefik before publishing

A platform administrator stages these changes in the
[platform chart](../platform-chart.md). Review existing access paths and
ownership first. Switching Traefik to ClusterIP can interrupt other LAN routes.

1. With `authorization.enabled` false, set `authorization.tailscale.enabled`,
   `httpsIngress` and `isolationManaged` to true in the Tailscale section.
   Keep `publishIngress` false. These changes prepare the proxy and isolation.
2. Verify the Traefik Service has no external IP or NodePorts. Check proxy
   labels, the actual NetworkPolicy and any other policies adding access.

   ```bash
   sudo k3s kubectl -n kube-system get service traefik -o wide
   sudo k3s kubectl -n kube-system describe networkpolicy platform-traefik-gateway-only
   sudo k3s kubectl get proxygroup platform-gateway
   sudo k3s kubectl -n tailscale get pods -l home-platform.hehmde.dev/gateway-proxy=platform-gateway
   ```

3. Verify the proxy can reach Traefik's web port. An unrelated Pod and a
   separate LAN client using the old address must fail. Set
   `authorization.tailscale.isolationAcknowledged` only after these checks.
   Follow the [authorization guide](../../helm/home-platform/AUTHORIZATION.md)
   for the exact controls and how to reverse isolation safely.

## Publish the shared origin

Coordinate with [application registration](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md).
Use one host for `authorization.domain` and `authorization.authHost`, such
as `platform-gateway.example.ts.net`. Its first label must match
`authorization.tailscale.hostname`. The portal origin must match `identity.authentik.baseUrl`. Every protected release uses that origin and a unique path.

After checking provider, binding, MFA and outpost assignment, acknowledge
`identity.authentik.policyConfigured`. For app-owned routing, review the
migration prerequisites before enabling `authorization.applicationOwnedGateway`
and `authorization.applicationOwnedGatewayMigrationAcknowledged`. Enable `authorization.enabled` to install
the shared portal and routing guards. Keep publication off while verifying
the app routes and isolation. Then enable `authorization.tailscale.publishIngress`.

```bash
sudo k3s kubectl -n platform get ingress platform-authentik-portal
sudo k3s kubectl -n kube-system get ingress platform-tailscale-gateway
```

Once the shared gateway checks pass, the [Atlas upgrade](../platform-chart.md#one-upgrade-on-a-prepared-gateway) can install the administrator map and its protected route together. Atlas does not change the shared publication switch.

Check the assigned DNS name and certificate. Resolve any naming collision
before sharing links. Verify member MFA and logout, nonmember denial,
off-tailnet denial and rejection of client-supplied identity headers.
For signed media, test upload and download while confirming unsigned access
fails. If checks fail, withdraw publication and preserve the isolation rules
while investigating.
