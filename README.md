# Home platform

Agent instructions and architecture are maintained in the shared [agent-team documentation](../gugum/agent-team/docs/home-platform/instructions.md).

Reusable Raspberry Pi infrastructure for family services. The platform owns the host baseline, K3s, shared MySQL,
shared Silo object storage, persistent volumes, generic application onboarding, and operational runbooks.

Start with:

- [Platform architecture](../gugum/agent-team/docs/home-platform/architecture.md)
- [Raspberry Pi bootstrap and PC deployment](../gugum/agent-team/docs/home-platform/runbooks/raspberry-pi-bootstrap.md)

Application repositories own their platform-consumption manifests and integration contracts. They consume platform
services over Kubernetes networking, must not duplicate the shared database/object-store workloads, and never mount
the platform data directories.

For initial setup, obtain trusted copies of the scripts and run `sudo bash scripts/setup-home-platform.sh` on the
initialized server. Setup installs the latest published private Home Platform chart. If Helm cannot already access
the chart, it prompts for a GitHub username and a classic personal access token with `read:packages`; the token is
stored base64-encoded, not encrypted, in root-only Helm registry configuration. Organization policy or SSO may also
require authorization. The GitHub token is separate from the Tailscale token used by platform setup.

After the experimental authentik service has been initialized, run
`sudo bash scripts/setup-home-platform.sh --configure-platform-administrator` to record the verified platform
administrator's authentik UID (64 lowercase hexadecimal characters). The script validates the format but does not
verify the identity. It creates an immutable `platform/platform-bootstrap` ConfigMap and preserves a valid existing
configuration on rerun. The experimental gateway must meet the security and integration requirements in
`helm/home-platform/AUTHORIZATION.md` before exposure.

An application opts in by setting `platformBootstrap.enabled: true` in the generic application chart and
reading `platform-bootstrap` / `administratorSubject` from its own namespace. An administrator must install or
upgrade the application using live Kubernetes access: Helm reads the immutable source ConfigMap in `platform` and
creates an immutable namespace-local copy. Offline rendering cannot perform this lookup and fails closed. The
platform chart's admission policy reserves that ConfigMap name cluster-wide for configured platform administrator
groups; namespace owners must not be able to change admission policies, bindings, RBAC or impersonate those groups.
Kubernetes workload creation, modification and exec must also be restricted where an application relies on this
identity, because a user who can alter its workload can bypass its environment configuration. Verify all controls
on the actual cluster before relying on the boundary.

The setup phase never changes an existing valid administrator identity. Changing or recovering an identity is an
explicit administrator operation: protect the existing state, delete and recreate the immutable source and each
replica with the verified UID, then restart or upgrade dependent workloads. Plan for temporary unavailability;
identity changes do not migrate existing application data or grants automatically.

To upgrade an existing platform release to the latest published chart without rerunning setup:

```bash
sudo env KUBECONFIG=/etc/rancher/k3s/k3s.yaml HELM_REGISTRY_CONFIG=/root/.config/helm/registry/config.json \
  helm upgrade home-platform oci://ghcr.io/hehmde-lab/home-platform/charts/home-platform \
  --namespace platform --reuse-values --wait --timeout 10m
```

This selects the latest successfully published chart, which can lag behind `main` if its publication is pending or
fails. Helm does not encrypt its stored registry credential; protect the server account and rotate the token when
needed. The upgrade is an explicit operator action and reuses the release's existing values.
