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

Interactive [setup](debian-bootstrap.md#2-install-the-platform) asks for the gateway domain once per run unless you supply the name in advance. On an existing installation, press Enter to keep the displayed domain.

Running `sudo bash scripts/setup-home-platform.sh` without a stage flag performs all three stages below **without confirmation**, including publication to the tailnet. Each stage rechecks K3s encryption, registry and reconciler Secrets, the managed release and its identity. A failed check stops the run and leaves completed stages in place.

Full setup sets the chart acknowledgements for isolation, identity policy and gateway ownership. It cannot test LAN reachability, MFA, account recovery or tailnet access for you. To check those before publication, start with `--platform-only` and run the stages separately.

For a platform upgrade without advancing these stages, use `--platform-only`. For recovery or individual stages, choose one stage per invocation after completing the corresponding checks below. Each invocation resolves the published chart again. A rerun preserves existing publication until explicitly changed.

1. Review the impact on LAN services, then run `sudo bash scripts/setup-home-platform.sh --prepare-isolation`. This switches Traefik to ClusterIP.
2. Verify isolation, MFA, administrator recovery, existing workload protection and [reconciler permissions](../../helm/home-platform/AUTHORIZATION.md). Run `sudo bash scripts/setup-home-platform.sh --gateway-ready` to enable the portal, admission controls and automatic reconciliation. First enablement leaves the portal unpublished.
3. Test the portal and isolation. Run `sudo bash scripts/setup-home-platform.sh --publish-ingress` to publish it. Verify DNS and TLS before enabling [application routes](../application-chart.md#deploy-a-protected-application).

When publishing the managed HTTPS ingress, setup uses the existing operator OAuth
client to approve the current verified gateway proxy for the matching Tailscale
Service. It checks the ingress, ProxyGroup and pod ownership and changes no
other hosts or tailnet access grants. Existing manual or automatic approval is
reused. The client needs `services` and `devices:core` permissions. If approval
fails, setup reports an error; fix the permission or registration problem and
rerun setup. An ingress may already have been published when that error occurs.
Approval establishes the service host, not a guarantee that a particular client
is authorized or can connect; verify DNS, TLS and the intended and denied paths.

All applications share one Tailscale ingress. Withdrawing it affects every app and the portal. Close an individual app by repeating its registration stage with routes disabled. Keep the shared provider and proxy group in place. For existing per-app hosts, follow [provider migration](../../helm/home-platform/AUTHORIZATION.md#migrate-from-per-application-providers) first.

## Isolate Traefik before publishing

Full setup applies the [platform chart](../platform-chart.md) settings below
for isolation and publication. Use them to review the changes or verify a
deliberately staged rollout. Review existing access paths and ownership first.
Switching Traefik to ClusterIP can interrupt other LAN routes.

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

Managed ARM64 setup installs [Atlas](../platform-chart.md#atlas) by default. Once the shared gateway checks pass, verify that only the administrator can open `/atlas/` and [start approved CronJobs](../platform-chart.md#manual-runs). Atlas does not change the shared publication switch.

Check the assigned DNS name and certificate. Resolve any naming collision
before sharing links. Verify member MFA and logout, nonmember denial,
off-tailnet denial and rejection of client-supplied identity headers.
For signed media, test upload and download while confirming unsigned access
fails. If checks fail, withdraw publication and preserve the isolation rules
while investigating.
