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

## Shared agent skills

The shared Hehmde Lab skills are maintained in the Gugum checkout at
`../gugum/gugum/.agents/skills/` in this local workspace. For relevant work, read the matching
`SKILL.md` there: `hehmde-task-context`, `hehmde-issue-workflow`,
`hehmde-result-verification`, or `hehmde-agent-handoff`. DevOps work can also use
`hehmde-kubernetes-helm`, `hehmde-pi-operations`, `docker-build-strategies`, and
`docker-compose-patterns`.
The Gugum checkout must be available at that path; if it is not, locate the skills in the
`hehmde-lab/gugum` repository. Skills supplement the platform instructions above.
