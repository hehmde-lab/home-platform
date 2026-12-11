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
The script creates a dedicated GitHub deploy key if needed. If it cannot access the repository, register the
displayed public key as a **read-only deploy key** in GitHub and rerun the same command; the private key stays in
the Pi user's `.ssh` directory. Setup pins GitHub's SSH host key, verifies the requested commit is on `main`,
and continues from a checkout at `~/home-platform`. Subsequent runs from that checkout can omit the commit to
reuse its pinned version, or specify a reviewed commit to update it. Local changes are never overwritten.
The GitHub key is separate from the Tailscale token used by platform setup.
