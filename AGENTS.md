# AGENTS.md

## Orientation

Before changing this platform, read:

1. [Platform architecture](docs/architecture.md)
2. [Raspberry Pi bootstrap and PC deployment](docs/runbooks/raspberry-pi-bootstrap.md)
3. The relevant application contract in that application's repository
4. The relevant operational runbook under `docs/runbooks/`

## Ownership rules

- This workspace owns Raspberry Pi host configuration, K3s, shared MySQL and MinIO, persistent storage, ingress
  routing and TLS, platform administrator credentials, generic onboarding, monitoring, and backup procedures.
- Application repositories own their workloads, schema migrations, object lifecycle, restricted application
  credentials, and manifests that provision their own database/account and bucket/policy/quota.
  They consume platform services over Kubernetes networking and never mount platform data paths.
- Never commit real credentials, recovery keys, database dumps, object backups, or kubeconfig files.
- Keep one MySQL workload and one MinIO workload attached to their respective data directories.
- Do not manipulate MinIO data files outside the MinIO API.
- Use `Retain` for stateful volumes and require a verified backup before destructive storage or database changes.
- Pin host, cluster, controller, database, and object-store versions. Record why a pin changes.
- Keep application provisioning idempotent and least-privileged.

Update `docs/architecture.md` whenever storage, security, tenancy, service endpoints, or platform ownership changes.
