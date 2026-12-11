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

For a persistent checkout on the Pi, first obtain a trusted copy of
`scripts/setup-repository.sh` and run it as the Pi administrator with `--prepare`. Register the displayed public
key as a **read-only deploy key** in the GitHub repository; the private key remains in the Pi user's `.ssh`
directory. Then run `bash scripts/setup-repository.sh --checkout <full-commit-id>`. The script pins GitHub's
SSH host key, verifies that the requested commit is on `main`, and checks it out under `~/home-platform`.
Subsequent runs with a reviewed commit update the clean checkout; local changes are never overwritten.
The GitHub key is separate from the Tailscale token used by `setup-home-platform.sh`.
