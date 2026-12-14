# Home Platform

Home Platform runs shared PostgreSQL, Silo object storage and Authentik on Debian 13 with K3s. Each application supplies one values file and receives restricted access to the services it requests.

Start with the [architecture](https://github.com/hehmde-lab/agent-team/blob/main/docs/home-platform/architecture.md) and the [platform contract](https://github.com/hehmde-lab/agent-team/blob/main/docs/platform-contract.md).

## Repository map

| Location | Purpose |
| --- | --- |
| [scripts](scripts/) | Initialize the host and install or upgrade a managed platform release |
| [helm/home-platform](helm/home-platform/) | Shared services, local storage, network policies and [gateway controls](helm/home-platform/AUTHORIZATION.md) |
| [helm/application](helm/application/README.md) | Workloads, provisioning, application registration and routes |
| [images](images/) and [workflows](.github/workflows/) | Build provisioning tools, package charts and publish application images |
| [tests](tests/) | Chart, script, identity and publication checks |

## Install and operate

Use a trusted checkout, persistent storage, root access and credentials for private GHCR packages and Tailscale. The initializer accepts ARM64 and AMD64. Published helper and application images target **Linux ARM64**. Verify all image manifests before choosing another architecture.

1. Follow the [Debian setup guide](https://github.com/hehmde-lab/agent-team/blob/main/docs/home-platform/runbooks/debian-bootstrap.md). Setup installs the private published chart and initializes Authentik. The gateway stays disabled on a fresh installation.
2. Review [security](https://github.com/hehmde-lab/agent-team/blob/main/docs/security.md) and [onboard an application](https://github.com/hehmde-lab/agent-team/blob/main/docs/home-platform/runbooks/application-onboarding.md).
3. Before rerunning setup, review the [platform upgrade procedure](https://github.com/hehmde-lab/agent-team/blob/main/docs/home-platform/platform-chart.md) and verify [backup and recovery](https://github.com/hehmde-lab/agent-team/blob/main/docs/home-platform/runbooks/backup-restore.md).

If setup reports a failed or pending release, inspect `helm history home-platform -n platform` in the correct cluster context. Follow [upgrade recovery](https://github.com/hehmde-lab/agent-team/blob/main/docs/home-platform/platform-chart.md#common-failures) before retrying. Preserve existing volumes, credentials and identity.

## Validate locally

From the repository root, use Helm to check the default charts without cluster credentials.

```sh
helm lint helm/home-platform
helm template home-platform helm/home-platform --namespace platform
helm lint helm/application
```

The application chart starts empty. Use the [example values](https://github.com/hehmde-lab/agent-team/blob/main/docs/home-platform/application-chart.md) to render workloads. Protected identity and gateway features also require live Kubernetes lookups.

[Project instructions](https://github.com/hehmde-lab/agent-team/blob/main/docs/home-platform/instructions.md) · [Images](https://github.com/hehmde-lab/agent-team/blob/main/docs/home-platform/images.md) · [CI/CD](https://github.com/hehmde-lab/agent-team/blob/main/docs/ci-cd.md)
