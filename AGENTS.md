# Home Platform project instructions

Start with the [repository map](README.md) and [team instructions](https://github.com/hehmde-lab/agent-team/blob/main/AGENTS.md). Use the [shared skills](https://github.com/hehmde-lab/agent-team/tree/main/.agents/skills) for the task. If the environment does not discover them, read the relevant `SKILL.md` directly in the team checkout.

## Choose the guides for the task

| Task | Read |
| --- | --- |
| Changing shared services or ownership | [Platform architecture](docs/architecture.md), [organization architecture](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/architecture.md) and [platform contract](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/platform-contract.md) |
| Preparing or upgrading a server | [Debian setup](docs/runbooks/debian-bootstrap.md), [platform chart](docs/platform-chart.md) and [recovery](docs/runbooks/backup-restore.md) |
| Provisioning application resources or changing chart defaults | [Application chart](docs/application-chart.md), [example values](docs/examples/application-values.yaml) and [onboarding](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md) |
| Changing identity, network access or gateway routes | [Security](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/security.md), [private access](docs/runbooks/tailscale-access.md) and [gateway controls](helm/home-platform/AUTHORIZATION.md) |
| Updating images or publishing artifacts | [Image selection](docs/images.md) and [CI/CD](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/ci-cd.md) |

For a change affecting an application, read its own `AGENTS.md`, README and relevant deployment values in that repository. Check both sides of the platform contract.

## Setup entry points

- Full platform setup runs through [setup-home-platform.sh](scripts/setup-home-platform.sh) with no stage flags, feature opt-ins, opt-outs or follow-up installers. Keep host preparation and platform services in that default path.
- Use [setup-application.sh](scripts/setup-application.sh) for every application installation and update, including provisioning, registration and activation. Keep app-specific choices in the application's values.
- When implementing a feature that needs setup, integrate it into the responsible script in the same change. Verify fresh setup and reruns, including failure handling. Extend missing support there instead of assigning operators another command or a manual Helm step.

Keep prerequisites, safety checks and explicit maintenance, migration or recovery choices separate from the standard setup procedure.

## Change rules

- Keep host configuration, K3s, storage, shared PostgreSQL and Silo, ingress controllers, TLS administration, operator credentials, reusable charts, provisioning, monitoring and recovery procedures with the platform. The `agent-team` repository owns shared onboarding standards.
- Keep setup, chart defaults and identity bootstrap application-independent. Use neutral examples and test fixtures. Applications own initial owner selection, Authentik registrations, groups, providers, policies and routes.
- Each app maintains one non-secret infrastructure values file for its workloads, provisioning, routing and gateway configuration. It owns its schema migrations, object lifecycle and restricted credentials. Use network services and never mount platform data paths in application Pods.
- Keep one writer per data directory and `Retain` on stateful volumes. Use the Silo API for all object operations. Require a verified backup before destructive storage or database changes.
- Pin host, cluster, controller, database and object store versions. Record why a pin changes. See [image selection](docs/images.md) for mutable chart defaults.
- Keep provisioning idempotent and least-privileged. Never commit credentials, recovery keys, database dumps, object backups or kubeconfigs. Reference Secrets by name and key.
- Check the [platform chart](docs/platform-chart.md) and [application chart](docs/application-chart.md) against affected values. Review the rendered resources and distinguish rendering from live verification of access controls.

Update platform architecture and affected guides whenever storage, security, tenancy, service endpoints or ownership change.
