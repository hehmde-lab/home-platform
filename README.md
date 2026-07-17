# Home platform

Reusable Raspberry Pi infrastructure for family services. The platform owns the host baseline, K3s, shared MySQL,
shared MinIO-compatible object storage, persistent volumes, generic application onboarding, and operational runbooks.

Start with:

- [Platform architecture](docs/architecture.md)
- [Kubernetes deployment guide](k8s/README.md)
- [Raspberry Pi bootstrap](docs/runbooks/raspberry-pi-bootstrap.md)

Application repositories own their platform-consumption manifests and integration contracts. They consume platform
services over Kubernetes networking, must not duplicate the shared database/object-store workloads, and never mount
the platform data directories.
