# Shared platform deployment

This guide deploys one shared MySQL instance and one shared MinIO instance for Gugum and future family services. The
platform base must be running before application manifests are applied.

## Prerequisites

- `kubectl` with cluster-administrator access
- `docker` with BuildKit/buildx for building the pinned MinIO images
- `kind` and Helm for the Windows local cluster, or pinned K3s on the Raspberry Pi
- host directories `/var/lib/platform/mysql` and `/var/lib/platform/minio` on the cluster's labelled storage node

Never commit the values used in the Secret commands below.

## Build the pinned object-store images

MinIO no longer publishes a maintained community `latest` image. Build the last upstream security release from the
checked-in source-build Dockerfiles:

```powershell
docker build -t home-platform/minio:RELEASE.2025-10-15T17-29-55Z images/minio
docker build -t home-platform/mc:RELEASE.2025-08-13T08-35-41Z images/mc
```

For Kind, load both images into the cluster:

```powershell
kind load docker-image home-platform/minio:RELEASE.2025-10-15T17-29-55Z --name home-platform
kind load docker-image home-platform/mc:RELEASE.2025-08-13T08-35-41Z --name home-platform
```

For Raspberry Pi, build `linux/arm64` OCI archives on a build machine and import them as described in the
[bootstrap runbook](../docs/runbooks/raspberry-pi-bootstrap.md).

## Local Kind cluster

1. Create persistent host directories:

   ```powershell
   New-Item -ItemType Directory -Force .\local-storage\mysql, .\local-storage\minio
   ```

2. Copy `kind/kind-config.local.example.yaml` to the ignored `kind/kind-config.local.yaml` and replace both host-path
   placeholders with absolute paths inside this workspace.
3. Create and label the cluster:

   ```powershell
   kind create cluster --name home-platform --config kind/kind-config.local.yaml
   kubectl label node home-platform-control-plane home-platform/storage=true
   ```

4. Install the maintained Traefik chart. The host-port values connect Kind's node ports 80/443 to host ports
   8080/8443 declared in the Kind configuration:

   ```powershell
   helm upgrade --install traefik oci://ghcr.io/traefik/helm/traefik `
     --version 40.2.0 `
     --namespace traefik --create-namespace `
     --set image.tag=v3.6.13 `
     --set service.enabled=false `
     --set ports.web.hostPort=80 `
     --set ports.websecure.hostPort=443
   ```

K3s already supplies Traefik and must not receive this separate Helm installation.

## Create platform administrator Secrets

Create the namespace first:

```bash
kubectl apply -f k8s/base/namespace.yaml
```

Generate strong unique values and create the administrator Secrets:

```bash
kubectl create secret generic platform-mysql-admin -n platform \
  --from-literal=MYSQL_ROOT_PASSWORD='<random root password>'

kubectl create secret generic platform-minio-admin -n platform \
  --from-literal=MINIO_ROOT_USER='platform-admin' \
  --from-literal=MINIO_ROOT_PASSWORD='<random admin password>'
```

These values remain platform-only. Never copy them into an application namespace.

## Deploy the platform base

Ensure the host directories exist and the node has `home-platform/storage=true`, then apply and wait:

```bash
kubectl apply -k k8s/base
kubectl rollout status deployment/mysql -n platform --timeout=300s
kubectl rollout status deployment/minio -n platform --timeout=300s
kubectl get pv,pvc -A
```

The advertised PV capacities describe scheduling intent; because both directories share the root ext4 filesystem,
they do not enforce quotas. Host free-space monitoring remains mandatory.

## Onboard an application

The platform base is now ready for an application's own consumption manifests. Follow that application's deployment
guide to create its restricted credential Secrets and provision its database/account and bucket/policy/quota.
Application provisioning Jobs may run in `platform` and reference platform administrator Secrets, but their manifests
belong in the application repository. The platform owns ingress manifests under `k8s/ingress/`; apply them after the
application namespace and any referenced TLS Secrets exist.

Applications connect to the shared services at:

```text
mysql.platform.svc.cluster.local:3306
minio.platform.svc.cluster.local:9000
```

## Administration and verification

Keep MySQL and MinIO administrative endpoints cluster-internal:

```bash
kubectl port-forward service/minio 9001:9001 -n platform
kubectl get pods -n platform
kubectl logs -n platform job/provision-gugum-mysql
kubectl logs -n platform job/provision-gugum-minio
```

Then deploy the application and verify its health, schema migration, and application-specific media or data flows.
Follow [the backup runbook](../docs/runbooks/backup-restore.md) before storing irreplaceable family media.
