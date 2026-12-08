# Home platform

Agent instructions and architecture are maintained in the shared [agent-team documentation](../gugum/agent-team/docs/home-platform/instructions.md).

Reusable Raspberry Pi infrastructure for family services. The platform owns the host baseline, K3s, shared MySQL,
shared MinIO-compatible object storage, persistent volumes, generic application onboarding, and operational runbooks.

Start with:

- [Platform architecture](../gugum/agent-team/docs/home-platform/architecture.md)
- [Raspberry Pi bootstrap and PC deployment](../gugum/agent-team/docs/home-platform/runbooks/raspberry-pi-bootstrap.md)

Application repositories own their platform-consumption manifests and integration contracts. They consume platform
services over Kubernetes networking, must not duplicate the shared database/object-store workloads, and never mount
the platform data directories.
