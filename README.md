# Home Platform

Home Platform runs shared PostgreSQL, Silo object storage and Authentik on Debian 13 with K3s. Each application supplies one values file and receives restricted access to the services it requests.

Start with the [architecture](docs/architecture.md) and the [platform contract](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/platform-contract.md).

## Repository map

| Location | Purpose |
| --- | --- |
| [Documentation](docs/) | Platform design, chart references, [examples](docs/examples/) and [operational runbooks](docs/runbooks/) |
| [scripts](scripts/) | Platform and application setup entry points and their helpers |
| [scripts/backup](scripts/backup/) | Host backup runtime and [systemd units](scripts/backup/systemd/) |
| [scripts/lib](scripts/lib/) | Shared shell functions for K3s encryption checks and platform credentials |
| [scripts/release](scripts/release/) | Application and platform release validation |
| [scripts/tailscale](scripts/tailscale/) | Tailscale bootstrap, domain discovery and gateway approval |
| [helm/home-platform](helm/home-platform/) | Shared services, local storage, network policies and [gateway controls](helm/home-platform/AUTHORIZATION.md) |
| [helm/application](helm/application/README.md) | Workloads, provisioning, application registration and routes |
| [images](images/) and [workflows](.github/workflows/) | Build [Atlas](images/atlas/README.md) and provisioning tools, package charts and publish application images |
| [tests](tests/) | Chart, script, identity and publication checks |

Run `lab verify` from the repository root with the [shared runner and pinned clients](https://github.com/hehmde-lab/agent-team/blob/main/docs/engineering/verification.md). The tests need loopback sockets for a disposable Kubernetes API. No live cluster is required.

## Install and operate

Use a trusted checkout, persistent storage, root access and credentials for private GHCR packages and Tailscale. The initializer accepts ARM64 and AMD64. Published helper and application images target **Linux ARM64**. Verify all image manifests before choosing another architecture.

**Full platform setup** uses one command on the server. Review the [Debian prerequisites](docs/runbooks/debian-bootstrap.md#1-check-the-host-and-access), [security](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/security.md) and [gateway impact](docs/runbooks/tailscale-access.md#managed-setup) first. Run from the directory containing the complete `scripts/` tree.

```bash
sudo bash scripts/setup-home-platform.sh
```

The script prepares the host, installs the platform and **publishes the gateway to the tailnet without pausing**. Full setup requires no stage flags, feature opt-ins, opt-outs or extra installation steps. [Verify the result](docs/runbooks/debian-bootstrap.md#3-verify-the-result) before onboarding applications.

**Every application installation and update** goes through [`scripts/setup-application.sh`](scripts/setup-application.sh). Follow the [application guide](docs/application-chart.md#deploy-a-protected-application) for release inputs, registration and activation.

Before rerunning platform setup, review the [upgrade procedure](docs/platform-chart.md#install-and-upgrade) and verify [backup and recovery](docs/runbooks/backup-restore.md). [Enrolling a dedicated USB backup disk](docs/runbooks/backup-restore.md#enroll-a-removable-disk) is a separate hardware decision.

If setup reports a failed or pending release, inspect `helm history home-platform -n platform` in the correct cluster context. Follow [upgrade recovery](docs/platform-chart.md#common-failures) before retrying. Preserve existing volumes, credentials and identity.

## Validate locally

From the repository root, use Helm to check the default charts without cluster credentials.

```sh
helm lint helm/home-platform
helm template home-platform helm/home-platform --namespace platform
helm lint helm/application
helm template example helm/application --namespace example -f docs/examples/application-values.yaml
```

The [application chart](docs/application-chart.md) starts empty. The [example values](docs/examples/application-values.yaml) render one API component with PostgreSQL and Silo provisioning. Protected identity and gateway features also require live Kubernetes lookups.

[Project instructions](AGENTS.md) · [Images](docs/images.md) · [CI/CD](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/ci-cd.md)
