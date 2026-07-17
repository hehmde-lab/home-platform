# Gugum platform integration

This contract defines everything the shared home platform provides to Gugum. Gugum remains responsible for its
backend/frontend workloads, Flyway migrations, media object lifecycle, and application authentication.

## Resources

| Resource | Value |
| --- | --- |
| Kubernetes namespace | `gugum` |
| MySQL database | `family_service` |
| MySQL account | `gugum_app` |
| MySQL endpoint | `mysql.platform.svc.cluster.local:3306` |
| MinIO bucket | `gugum-media` |
| MinIO endpoint | `http://minio.platform.svc.cluster.local:9000` |
| Browser-facing MinIO endpoint | `http://media.gugum.local:8080` for Kind; replace the port/host for the Pi ingress |
| Initial bucket quota | 1,500 GB |

The database account has privileges only on `family_service`. The object-store account can locate and list the
`gugum-media` bucket and get, put, delete, and manage multipart uploads only beneath that bucket.
The `gugum` namespace carries `home-platform/mysql-client=true` and `home-platform/minio-client=true` labels so the
platform NetworkPolicies allow only its declared service connections.

## Gugum Secret contract

The Gugum namespace contains a Secret named `gugum-platform-secret` with these keys:

```text
MYSQL_USERNAME
MYSQL_PASSWORD
MINIO_ACCESS_KEY
MINIO_SECRET_KEY
```

The values must match the platform-side `gugum-platform-provisioning` Secret used by the provisioning Jobs. Platform
administrator/root credentials are never copied into the Gugum namespace.

Generate URL-safe values so they can be consumed safely by the idempotent provisioning Jobs. The MySQL password and
MinIO access key should be hexadecimal or alphanumeric; the MinIO secret must not contain shell metacharacters.

## Deployment order

1. Deploy the platform base and wait for MySQL and MinIO readiness.
2. Create `gugum-platform-provisioning` in `platform` and `gugum-platform-secret` in `gugum` with matching restricted
   credentials.
3. Apply `k8s/applications/gugum` and wait for both provisioning Jobs to complete.
4. Deploy the Gugum application manifests.
5. Verify Flyway migration, login, direct signed upload, preview generation, viewing, download, and deletion.

Gugum's Docker Compose environment remains an isolated application-development stack. It is not the shared home
platform and must not be used as the production database or object store.
