# Platform image builds

## MinIO server

`images/minio/Dockerfile` builds unmodified MinIO source at `RELEASE.2025-10-15T17-29-55Z`, the final upstream
security release before the community repository was archived. The upstream project is AGPL-3.0 licensed. Preserve
the version pin and source attribution when publishing an image.

## MinIO client

`images/mc/Dockerfile` builds the short-lived provisioning client at `RELEASE.2025-08-13T08-35-41Z`. The client image
is used only by provisioning/administration Jobs and is not a long-running service.

Before changing either pin:

1. Review upstream release/security notes and repository maintenance status.
2. Build both `linux/amd64` and `linux/arm64` images.
3. Run the Gugum provisioning Jobs against an isolated MinIO instance.
4. Verify signed upload, stat, preview creation, download, deletion, quota, and backup/restore.
5. Record the new source tag and why it is safe to adopt.
