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

For initial setup, obtain a trusted copy of this repository and run
`sudo bash scripts/setup-home-platform.sh --repository-commit <full-commit-id>` as the Pi administrator.
When a checkout or update is needed, setup prompts without echo for a GitHub fine-grained token with read-only
Contents access to `hehmde-lab/home-platform`. The token is held only for that invocation; an organization owner
may need to approve it. Setup verifies the requested commit is on `main` and continues from a checkout at
`~/home-platform`. Subsequent runs from that clean checkout can omit the commit to reuse its pinned version,
or specify a reviewed commit to update it. Local changes are never overwritten. The GitHub token is separate
from the Tailscale token used by platform setup.
