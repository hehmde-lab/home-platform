# Home platform

Application repositories manually dispatch their own caller workflow, which invokes the reusable Home Platform image workflow pinned to a reviewed commit. The caller must be a simple-named `hehmde-lab` repository, dispatched from its `main` branch; the source and GHCR destination derive from the caller and the triggering commit is pinned throughout the run. The caller's `GITHUB_TOKEN` supplies source access and package write permission; no cross-repository source token or project selector is used. The workflow still executes the caller's Dockerfiles, so restrict who can write the application's `main` and dispatch its workflow. Branch protection is recommended; an unprotected `main` relies entirely on repository write access. Only share this reusable workflow with trusted private organization repositories. GitHub private-workflow access and package-level Actions write access must be configured before use.

Agent instructions and architecture are maintained in the shared [agent-team documentation](../gugum/agent-team/docs/home-platform/instructions.md).

Reusable Raspberry Pi infrastructure for family services. The platform owns the host baseline, K3s, shared PostgreSQL,
shared Silo object storage, persistent volumes, generic application onboarding, and operational runbooks.

Start with:

- [Platform architecture](../gugum/agent-team/docs/home-platform/architecture.md)
- [Raspberry Pi bootstrap and PC deployment](../gugum/agent-team/docs/home-platform/runbooks/raspberry-pi-bootstrap.md)

Application repositories own their platform-consumption manifests and integration contracts. They consume platform
services over Kubernetes networking, must not duplicate the shared database/object-store workloads, and never mount
the platform data directories.

For setup and upgrades, obtain trusted copies of the scripts and run `sudo bash scripts/setup-home-platform.sh` on the
initialized server. Setup installs or upgrades the managed release to the latest published private Home Platform chart, preserving configured values. It refuses unmarked or failed releases, downgrades, legacy MySQL resources, and missing Silo state; use the recovery or migration runbooks for those cases. On reruns it reuses existing credentials and the Tailscale operator OAuth Secret. These checks do not compare all chart resources: an upgrade may change or remove resources. Review the old and target release and verify backups and recovery before upgrading stateful services. If Helm cannot already access
the chart, it prompts for a GitHub username and a classic personal access token with `read:packages`; the token is
stored base64-encoded, not encrypted, in root-only Helm registry configuration. Organization policy or SSO may also
require authorization. The GitHub token is separate from the Tailscale token used by platform setup. Setup also initializes
experimental authentik using Helm, while leaving the authorization gateway disabled.

Setup checks `platform/ghcr-pull` and `platform/platform-authentik-reconciler`. If the
platform pull Secret is missing, it prompts separately for a GHCR username and package
read token and creates a namespace-local registry Secret. After Authentik is running,
it prompts for an API token for a **pre-existing, properly scoped non-superuser
service account** and creates the reconciler Secret. Configure the account and its
permissions as described in [AUTHORIZATION.md](helm/home-platform/AUTHORIZATION.md);
setup does not grant or verify those permissions. It never replaces an existing Secret,
and rejects a Secret with the wrong type or missing key. Rotate credentials separately.
Missing credentials require an interactive terminal; a fresh Authentik installation
may need to pause after bootstrap while the administrator creates the service account.
Create and manage each application's own namespace-local pull Secret separately.

On first use, enter a gateway name at the prompt, or provide it explicitly:

```bash
sudo env HOME_PLATFORM_GATEWAY_NAME=platform-gateway bash scripts/setup-home-platform.sh
```

Replace the example with your own single DNS label. Setup reads the tailnet suffix from the registered operator using
its existing restricted OAuth client; failure to discover an unambiguous suffix stops identity setup. On a fresh install
it first installs the base release and operator, then performs a second Helm upgrade to initialize authentik. If
discovery fails, the base release remains installed and setup can be retried. It waits for the bootstrap Jobs and
authentik deployments, but does not create an HTTPS endpoint or validate the gateway. Check the actual address assigned
by Tailscale before enabling it: name collisions can change that address. Existing authentik settings are preserved and an origin change
requires a separately reviewed upgrade. The chart also supports direct Helm deployment with explicit identity values;
see [AUTHORIZATION.md](helm/home-platform/AUTHORIZATION.md). Protect the generated `platform-authentik` Secret,
installation identity and PostgreSQL data together for recovery.

After the experimental authentik service has been initialized, obtain and verify the platform administrator's
64-character lowercase authentik UID. Set the non-secret `platformBootstrap.administratorSubject` Helm value in
an operator-controlled values file and upgrade the platform release. The chart creates the immutable
`platform/platform-bootstrap` ConfigMap. An empty value leaves bootstrap unconfigured, so applications opting in
cannot deploy until the UID is set. The chart validates format, not the selected identity or its group membership.
Existing standalone `platform-bootstrap` ConfigMaps created by older setup scripts are not adopted automatically;
retain them and rehearse an explicit Helm ownership migration before upgrading. Do not use Helm's chart-wide
`--take-ownership` for this migration: it can adopt other conflicting resources.

With the platform chart and its admission policy already installed, configure the UID interactively:

```bash
read -r -p 'Verified authentik administrator UID: ' platform_administrator_uid
sudo env KUBECONFIG=/etc/rancher/k3s/k3s.yaml HELM_REGISTRY_CONFIG=/root/.config/helm/registry/config.json \
  helm upgrade home-platform oci://ghcr.io/hehmde-lab/home-platform/charts/home-platform \
  --namespace platform --reuse-values --set-string "platformBootstrap.administratorSubject=$platform_administrator_uid" \
  --wait --timeout 10m
unset platform_administrator_uid
```

An application opts in by setting `platformBootstrap.enabled: true` in the generic application chart and
reading `platform-bootstrap` / `administratorSubject` from its own namespace. An administrator must install or
upgrade the application using live Kubernetes access: Helm reads the immutable source ConfigMap in `platform` and
creates an immutable namespace-local copy. Offline rendering cannot perform this lookup and fails closed. The
platform chart's admission policy reserves that ConfigMap name cluster-wide for configured platform administrator
groups; namespace owners must not be able to change admission policies, bindings, RBAC or impersonate those groups.
Kubernetes workload creation, modification and exec must also be restricted where an application relies on this
identity, because a user who can alter its workload can bypass its environment configuration. Verify all controls
on the actual cluster before relying on the boundary.

The chart rejects changing or removing an existing administrator UID and marks the source ConfigMap for retention.
Changing or recovering an identity requires an administrator-led, tested recovery procedure for the immutable source,
application replicas and dependent workloads. Plan for temporary unavailability; identity changes do not migrate
existing application data or grants automatically. Protect the retained identity and verify recovery before uninstall,
rollback or replacement.

To upgrade an existing platform release manually:

```bash
sudo env KUBECONFIG=/etc/rancher/k3s/k3s.yaml HELM_REGISTRY_CONFIG=/root/.config/helm/registry/config.json \
  helm upgrade home-platform oci://ghcr.io/hehmde-lab/home-platform/charts/home-platform \
  --namespace platform --reset-then-reuse-values --wait --timeout 10m
```

This selects the latest successfully published chart, which can lag behind `main` if its publication is pending or
fails. Helm does not encrypt its stored registry credential; protect the server account and rotate the token when
needed. The upgrade is an explicit operator action and preserves the release's existing values. Verify prerequisites and rehearse stateful changes before upgrading.

### Recover a failed Helm upgrade

An upgrade can partially apply resources before it fails. Inspect `helm -n platform history home-platform`, the failed
release's status and values, and the health and ownership of affected resources before retrying. Do not automatically
roll back or use `--force-conflicts`, `--force-replace`, or `--take-ownership`: these can affect unrelated resources.
The setup script intentionally stops for a failed or pending release.

For the observed `platform-local` StorageClass conflict on only the `helm.sh/chart` label owned by
`kubectl-client-side-apply`, a retry with Helm's client-side apply (`--server-side=false`) recovered the release.
Before choosing that remedy, verify the target chart version, release values, other field ownership, and storage
and service health; client-side apply changes update behavior for the upgrade and is not a universal conflict fix.
After an operator-reviewed retry, verify the release status, PostgreSQL and Silo rollouts, bound volumes, and
Tailscale operator. A Helm dry run does not establish that applying the upgrade will succeed.
