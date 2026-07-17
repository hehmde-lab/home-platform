# Home platform

Reusable Raspberry Pi infrastructure for family services. The platform owns the host baseline, K3s, shared MySQL,
shared MinIO-compatible object storage, persistent volumes, application provisioning, and operational runbooks.

Start with:

- [Platform architecture](docs/architecture.md)
- [Kubernetes deployment guide](k8s/README.md)
- [Raspberry Pi bootstrap](docs/runbooks/raspberry-pi-bootstrap.md)
- [Gugum integration contract](docs/applications/gugum.md)

Application repositories consume platform services over Kubernetes networking. They must not duplicate the platform
database/object-store workloads or mount the platform data directories.
