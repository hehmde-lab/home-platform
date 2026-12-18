# Images and runtime dependencies

The managed server uses upstream PostgreSQL, Silo and Authentik images. Home Platform builds Atlas, the backup exporter and two short-lived provisioning tools. App teams choose their workload images. See [CI/CD](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/ci-cd.md) for publication, permissions and scan reports.

## Implemented

[Platform defaults](../helm/home-platform/values.yaml) and [application defaults](../helm/application/values.yaml) define image selection. Managed setup selects the published chart and resolves each required Home Platform image independently. Check the effective values before rollout.

| Image | Where and why it runs |
| --- | --- |
| `postgres:17.11` pinned by digest | `postgres.image` supplies the server and the database Jobs for Authentik and apps. The server runs as UID 999 with `PGDATA` under its mounted claim. Keep the two charts' client and server versions compatible. |
| `docker.io/pgsty/silo` pinned by digest | `silo.image` serves private S3 objects. Silo keeps the `MINIO_ROOT_USER` and `MINIO_ROOT_PASSWORD` environment names for compatibility. The server runs as UID and GID 1000 by default. |
| `busybox:1.37.0` | `silo.initImage` runs as root before Silo starts and changes ownership of the mounted directory. |
| `ghcr.io/goauthentik/server:2026.8.5` pinned by digest | Authentik server, worker, bootstrap and reconciliation use this image. The application reconciliation hook pins it separately. Verify the two charts together. |
| `ghcr.io/nginx/nginx-unprivileged:1.30.9-alpine` | The gateway's API error service handles authentication errors without sending an interactive login page to an API client. |
| [Atlas](../images/atlas/Dockerfile) | The optional platform map runs as UID and GID 65532. Its Go 1.27.5 builder tests the module before cross-compiling a static server with embedded web assets. The runtime contains only that binary and uses the mounted Kubernetes CA for API requests. |
| [Backup exporter](../images/backup/Dockerfile) | The host creates a short-lived Pod from the chart's `home-platform-backup-export` PodTemplate. The Pod runs as UID and GID 65532. The host invokes `/usr/bin/python3 /app/export.py` over `kubectl exec -i` and handles disk access and K3s recovery material. Debian 13 supplies PostgreSQL 17 clients and the S3 SDK for Python. Keep the client major version compatible with the database server. |
| [mc](../images/mc/Dockerfile) | Silo provisioning uses `silo.clientImage` in the application chart. The Dockerfile builds the pinned S3 administration client from source and includes its AGPL license in the Debian slim runtime. |
| [kubectl](../images/kubectl/Dockerfile) | `tooling.kubectlImage` combines kubectl 1.36.8 with BusyBox shell tools. It creates or checks the app Secret and reads credentials into the provisioning Jobs. |

The K3s version selects the bundled Traefik controller. `tailscaleOperator.version` pins the separate operator chart. Review controller and proxy compatibility when changing either version.

## Application images

Set a positive numeric [`USER`](https://docs.docker.com/reference/dockerfile/#user) in the final image stage, for example `USER 10001:10001` or `USER 101`. Make application files readable and scratch directories writable by that user. Test startup and any operations that write temporary files.

The [application image workflow](../.github/workflows/publish-application-images.yml) builds each component on a native `ubuntu-24.04-arm` runner. Choose ARM64-compatible build tools and base images for every stage. The workflow retains intermediate layers per repository, component and UTC week. Compare the BuildKit cache export time on the first build of the week with a repeat build and a source-only change. Check that dependency layers report `CACHED` on the latter two builds.

The workflow pulls each Linux ARM64 candidate by digest and checks its configured user before recording the component for release. A missing, named or root user blocks promotion. Applications pinned to a previous workflow must update their pin to a reviewed commit containing this check. Inspect prebuilt and previously published images separately.

## Build Atlas

From the repository root, run `docker build --platform linux/arm64 ./images/atlas` to test and build the production image locally. The pinned Go builder uses the stable patch available at introduction. Review Go security fixes and rerun the tests when updating it.

## Publish changed images

The [platform image workflow](../.github/workflows/publish-platform-images.yml) compares the trees before and after each push to `main`. Each changed directory selects its own image once, even across multiple commits.

| Directory | Image |
| --- | --- |
| `images/atlas/` | `atlas` |
| `images/backup/` | `backup` |
| `images/mc/` | `mc` |
| `images/kubectl/` | `kubectl` |

Adding, editing or deleting a file in a directory counts. Moving a file between two image directories selects both. Changes confined to charts, shared documentation or the workflow itself publish no images. A reverted change within the same push leaves no difference to build.

There is no weekly or manual full rebuild. Retry a failed image job from its original GitHub Actions run only if no newer build has superseded it. Rerunning an older job can move `latest` backwards. Review upstream security updates and change the affected Dockerfile or dependency pin to publish a new build.

The workflow promotes each scanned build to `ghcr.io/hehmde-lab/home-platform/<image>:latest`. A new image release needs no chart edit or republication. Each setup script resolves the tools it needs once per run using the host Helm registry login. It records the selected digests in Helm so all stages use the same builds. Publishing a new image leaves running installations unchanged.

| Setup script | Default images | How to retain a specific release |
| --- | --- | --- |
| [Platform](../scripts/setup-home-platform.sh) | Atlas on ARM64 and the backup exporter for enrolled or already enabled backups | Set `atlas.image` or `backup.image` to the full repository and digest reference from the corresponding artifact's `image.txt`. |
| [Application](../scripts/setup-application.sh) | `kubectl` for database or media provisioning and `mc` for media provisioning | Set `tooling.kubectlImage.tag` or `silo.clientImage.tag` to the `sha256:…` digest. Custom repositories and tags retain their configured values. |

Review the matching `trivy-<image>` artifacts. Keep the exact dashboard icon endpoint covered by Atlas build tests. For the backup exporter, build locally with `docker build --platform linux/arm64 ./images/backup`. The [backup PodTemplate](runbooks/backup-restore.md#install-or-upgrade-the-exporter) stores the resolved digest for future exports. Keep the matching host scripts and prior digest for rollback.

## Select and update a build

1. Verify architecture support for every image. The publishing workflows target `linux/arm64`. Server initialization also supports AMD64, which requires compatible images and reviewed chart overrides.
2. Review upstream advisories separately from the helper scans. Trivy reports HIGH and CRITICAL findings. Their presence alone does not block promotion. A rebuild does not automatically advance upstream source pins.
3. Confirm namespace-local pull credentials. For private images, the application chart can reference `ghcr-pull` in both the platform and app namespaces. Helm registry login is separate. See [chart conventions](../helm/application/README.md).
4. Record old and new digests. Direct Helm renders of the application chart use `latest` and `Always` for the provisioning tools by default. Managed registration resolves these tags before creating Jobs. App containers use `image.digest` separately.
5. Test provisioning, identity checks and signed object operations in isolation. Verify a [recoverable backup](runbooks/backup-restore.md) and schedule downtime for shared server restarts.

Keep prior images available. Rolling Helm back to a mutable tag can still select a newer build. Check storage and schema compatibility before reverting a server image.
