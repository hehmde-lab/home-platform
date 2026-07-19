# Home platform architecture

This is the canonical architecture for the reusable home-server platform that hosts Gugum and may later host other
family services. Application repositories contain their workloads and the manifests that consume this platform;
shared host, database, object-storage, and cluster infrastructure belongs here.

The Helm chart implements the initial shared-service topology. An application is usable only after the platform
chart and that application's consumption manifests have both been applied.

## Repository map

| Path | Responsibility |
| --- | --- |
| `docs/architecture.md` | Platform decisions, boundaries, and operational requirements. |
| `docs/runbooks/` | Raspberry Pi bootstrap, recovery, and recurring operational procedures. |
| `images/` | Reproducible source builds for platform images that are no longer safely published upstream. |
| `kind/` | Local multi-project cluster configuration. |
| `helm/home-platform/` | Helm chart for the platform namespace, retained local storage, MySQL, MinIO, network policies, and platform-owned ingress. All non-secret deployment settings live in `values.yaml`. |

## Goals and boundaries

- Run several low-traffic family services on one Raspberry Pi without deploying a database and object store per app.
- Provide one platform-managed MySQL instance and one platform-managed MinIO instance.
- Isolate applications through databases, database users, buckets, restricted object-store accounts, Kubernetes
  namespaces, and network policy rather than by sharing schemas or storage credentials.
- Keep persistent state on locally attached SSD storage and keep application containers replaceable.
- Prefer a simple, observable single-node design over simulated high availability on one physical machine.
- Treat the Pi, USB controller, power supply, and SSD as one failure domain. Kubernetes restarts are useful, but they
  do not make a single host or drive highly available.

The platform owns the host OS, Kubernetes runtime, ingress infrastructure, shared MySQL, shared MinIO, persistent
storage, ingress routing and TLS, platform administrator credentials, monitoring, backup jobs, and declarative
application onboarding. Each application owns its schema migrations, database contents, MinIO object lifecycle,
application behaviour, and application-only workloads.

## Current Raspberry Pi baseline

The following configuration was observed on 2026-07-18 and is the starting point for the platform:

| Component | Current configuration |
| --- | --- |
| Computer | Raspberry Pi 5 with 16 GB RAM |
| Operating system | Raspberry Pi OS, booting directly from USB storage |
| Primary storage | Samsung Portable SSD T5 EVO, marketed as 2 TB and reported by Linux as approximately 1.8 TiB |
| Boot partition | `/dev/sda1`, 512 MiB FAT32, mounted at `/boot/firmware` |
| Root partition | `/dev/sda2`, ext4, mounted at `/`, occupying the remaining SSD capacity |
| Initial root usage | Approximately 6.8 GiB |
| Swap | 2 GiB zram plus an additional 2 GiB swap device; no new swap partition is required |

`/dev/sda` is an observed device name, not a durable platform identifier. Configuration must use stable filesystem
paths and filesystem UUIDs when a separate filesystem is introduced.

### Hardware requirements

- Use a stable Raspberry Pi 5 power supply capable of 5 V / 5 A; the official 27 W USB-C supply is the reference.
- Use active cooling suitable for sustained container, database, and FFmpeg workloads.
- Connect the server through wired Gigabit Ethernet for normal operation.
- Connect the T5 EVO to a blue USB 3 port and verify that Linux uses UASP with `lsusb -t`.
- Keep the SSD physically supported so movement cannot interrupt its USB connection.
- A UPS with clean shutdown support is strongly recommended because MySQL and MinIO are write-heavy stateful
  services.

### Host requirements

- Run a 64-bit Raspberry Pi OS release and apply security updates before platform deployment.
- Configure a DHCP reservation or stable LAN address and a stable hostname.
- Use SSH keys for administration. Disable password SSH only after key-based recovery access is verified.
- Enable Raspberry Pi memory cgroups before installing K3s by adding `cgroup_memory=1 cgroup_enable=memory` to the
  existing single line in `/boot/firmware/cmdline.txt`, then rebooting.
- Enable and verify the periodic TRIM timer. Confirm discard support for the USB bridge before relying on it. The
  observed T5 EVO may require the documented udev UNMAP workaround before it reports discard support; use that
  workaround only after its temporary setting and a real `fstrim` request both succeed:

  ```bash
  lsblk --discard
  sudo systemctl enable --now fstrim.timer
  systemctl status fstrim.timer
  ```

- Monitor temperature, throttling, free disk space, SSD health where the USB bridge exposes it, and Kubernetes node
  conditions.
- Avoid unattended host reboots while backups, schema migrations, or MinIO maintenance are active.

### Kubernetes distribution and ingress

- Use a pinned ARM64 K3s release in single-server mode. Protect the administrator kubeconfig as a root-equivalent
  credential.
- Use the Traefik controller bundled with the pinned K3s release. The community `ingress-nginx` project was retired
  in 2026 and is not a suitable foundation for a new long-lived platform.
- Platform ingress resources select the `traefik` ingress class. Platform-owned path routing may use Traefik
  middleware when it is necessary to preserve an application's existing HTTP paths.
- Use static `local` PersistentVolumes with node affinity and `Retain` for platform state. Their paths may be
  directories on the root SSD initially and dedicated mounted filesystems later.
- Label the node with platform-owned storage labels rather than application-owned labels.
- Do not expose the Kubernetes API, kubelet, MySQL, or the MinIO administration console directly to the public
  internet.

## Storage model

The initial platform keeps the existing single ext4 root filesystem. MySQL and MinIO use separate directories rather
than separate partitions:

```text
/dev/sda2 (ext4, mounted at /)
├── /var/lib/platform/mysql
└── /var/lib/platform/minio
```

`/var/lib` is used because these directories contain persistent, mutable service state. They are ordinary
directories in the initial design, even though Kubernetes mounts them into containers. No additional `/etc/fstab`
entries are required.

This layout avoids a risky offline shrink of the working root filesystem and lets MySQL and MinIO share unused
capacity. Its trade-off is the absence of a hard filesystem boundary: MinIO, MySQL, container images, logs, or a
runaway process can consume space needed by the others.

### Capacity safeguards

- Keep at least 200 GB free on the host SSD for the OS, Kubernetes images, logs, MySQL, temporary preview processing,
  updates, and operational recovery.
- The sum of configured MinIO bucket quotas must initially remain at or below 1,600 GB. A bucket quota is a
  best-effort application safeguard, not a filesystem boundary.
- Warn when the root filesystem reaches 80% usage and treat 90% as critical.
- Monitor both bytes and inodes. Kubernetes PV capacity declarations do not impose filesystem quotas on directories
  that share one ext4 filesystem.
- Review capacity before adding an application, increasing an upload limit, or enabling MinIO versioning.
- If capacity isolation becomes necessary, migrate MinIO to a dedicated locally attached XFS filesystem instead of
  repartitioning a live service in place.

The platform creates the host directories before deploying workloads:

```bash
sudo install -d -m 0755 /var/lib/platform/mysql
sudo install -d -m 0755 /var/lib/platform/minio
```

Workload-specific ownership must be applied by the deployment or initialization process. Do not make either path
world-writable. MinIO must have exclusive ownership of its data directory; users, backup scripts, SMB/NFS servers,
and other applications must not edit MinIO's internal files. Backups and migrations use the MySQL and S3 APIs.

## Kubernetes topology

The cluster uses a platform namespace plus one namespace per application:

```text
Raspberry Pi host
└── Kubernetes single-node cluster
    ├── platform namespace
    │   ├── mysql Service + one MySQL workload
    │   ├── minio Service + one MinIO workload
    │   ├── platform storage claims
    │   └── monitoring and backup jobs (planned)
    ├── gugum namespace
    │   ├── Gugum backend and frontend
    │   └── Gugum application Secrets
    └── <other-service> namespace
        └── that application's workloads and Secrets
```

Applications consume shared services over Kubernetes networking. They never mount the platform's MySQL or MinIO
host paths. Expected internal service addresses are:

```text
mysql.platform.svc.cluster.local:3306
minio.platform.svc.cluster.local:9000
```

MySQL is cluster-internal only. The MinIO console is cluster-internal and exposed temporarily with a port-forward for
administration. The S3 API may have a browser-reachable ingress because Gugum uses signed direct uploads and
downloads; that ingress does not make a bucket public.

Network policies should allow application workloads to reach only the required platform service ports and should
restrict database and administrative endpoints from the LAN.

## Shared MySQL requirements

- Run exactly one MySQL workload against `/var/lib/platform/mysql`.
- Give every application a separate database and a separate non-root account. For example, Gugum owns the
  `family_service` database through a dedicated `gugum_app` account.
- An application's account receives privileges only for its own database. Applications never receive the MySQL root
  password and cannot create or inspect another application's database.
- Keep platform administrator credentials in a platform-owned Secret. Put each application's database credentials in
  that application's namespace.
- Each application runs Flyway or an equivalent migration tool only against its own database.
- Platform upgrades must preserve compatibility with every hosted application's database driver and migration path.
- Back up databases consistently through MySQL tools; copying live files from the data directory is not a valid
  logical backup.

The initial resource envelope is a 512 MiB memory request, a 2 GiB memory limit, a 250 millicore CPU request, and a
one-core CPU limit. These are starting guardrails and must be adjusted from observed working-set, buffer-pool, and
query-latency metrics.

## Shared MinIO requirements

- Run exactly one MinIO workload against `/var/lib/platform/minio`.
- Give every application a private bucket, a dedicated application account, and a bucket-scoped least-privilege
  policy. Gugum uses `gugum-media`; another application must not store objects in that bucket.
- Keep MinIO root credentials in a platform-owned Secret and never inject them into application workloads.
- Put each application's restricted S3 access key and secret in that application's namespace.
- Keep object keys server-generated where the application requires authorization or ownership guarantees.
- Do not allow any non-MinIO process to read, rename, delete, back up, or otherwise manipulate files inside the MinIO
  data directory.
- Pin the MinIO container version or digest. Do not operate the shared platform on an unreviewed `latest` image.
- Configure CORS per approved browser origin and keep all buckets private. Issue short-lived signed URLs only after
  application authorization.
- Gugum's approved local browser origins include `http://hehmde-pi.local:8080`; `:18080` is also retained for an
  alternate Kind mapping when the standard port is already occupied.

The initial resource envelope is a 1 GiB memory request, a 2 GiB memory limit, a 250 millicore CPU request, and a
one-core CPU limit. Preview processing belongs to Gugum rather than MinIO and must remain bounded independently.

The upstream MinIO community repository was archived in 2026 and stopped publishing maintained community binaries.
The platform therefore builds the last upstream security release from source instead of consuming the obsolete
`quay.io/minio/minio:latest` image. This is a bounded compatibility choice, not a permanent maintenance strategy;
evaluate a maintained S3-compatible replacement before exposing the service outside the trusted home network or when
new unpatched vulnerabilities are disclosed.

## Credentials and provisioning

Shared infrastructure does not mean shared application credentials:

| Credential | Owner | Consumers |
| --- | --- | --- |
| MySQL root/admin | Platform | Platform provisioning and recovery only |
| Application database account | Application namespace | That application's workloads only |
| MinIO root/admin | Platform | Platform provisioning and recovery only |
| Bucket-scoped MinIO account | Application namespace | That application's workloads only |
| TLS private keys | Platform or ingress controller | The terminating ingress component only |

Application onboarding must be repeatable and idempotent: create the application database and account, create its
bucket and object-store account, apply the least-privilege policy, then write only restricted credentials into the
application namespace. The `home-platform` chart is the single source for onboarding configuration. Do not commit
real credentials to either repository. The chart applies platform services and the onboarding RBAC as ordinary
resources, then runs credential and database/bucket provisioning as post-install/post-upgrade Jobs. This ensures
the Jobs do not wait on services Helm has not yet created.

## Backups and recovery

Partitions, Kubernetes `Retain`, and multiple directories on one SSD are not backups. The initial MinIO topology is a
single-node, single-drive deployment with no drive redundancy.

- Store at least one encrypted backup on a physically separate device or remote system.
- Back up each MySQL database with a consistent logical or tested physical procedure.
- Back up MinIO through S3-aware tooling such as `mc mirror`; never copy its internal data files while it is running.
- Keep database backups and object backups associated with the same documented recovery point when application
  consistency matters.
- Back up encryption and recovery keys separately from encrypted backup media.
- Test restoration into an isolated namespace at least quarterly and after changing the backup format or tooling.
- Document recovery time, restored object/database counts, and integrity checks. Include Ukrainian text in database
  restore verification.

## Operations and observability

At minimum, the platform must expose or check:

- host temperature, throttling, RAM, swap, filesystem bytes/inodes, and SSD errors;
- Kubernetes node readiness and `DiskPressure`/`MemoryPressure` conditions;
- MySQL availability, connections, slow queries, storage growth, and backup age;
- MinIO health, bucket usage/quota, failed requests, storage growth, and backup age;
- application dependency health without exposing administrator credentials;
- certificate expiry if TLS is enabled.

Platform service upgrades require a maintenance window because every hosted application shares them. Before an
upgrade, verify a recent backup, read the database/object-store release notes, test the new version with application
health checks, and retain a documented rollback or restore path.

## Application integration

The `home-platform` chart owns versioned onboarding settings for each hosted application: database/account,
bucket/policy/quota, restricted credential Secret, runtime contract ConfigMap, browser-facing object endpoint, and
ingress route. Gugum uses one external host: `/gugum` serves the UI, `/gugum/api` serves its API, and `/media` forwards
signed object requests to MinIO. The media route strips only `/media` before proxying and retains the original host,
method, body, and query string, preserving MinIO's S3 signature. Application charts consume the resulting Secret and
ConfigMap without administrator credentials.

The platform base can be upgraded independently from an application only while those contracts remain compatible.
Breaking endpoint, credential, database-version, or S3-policy changes require coordinated application updates and a
tested rollback path.

## Upstream references

- [Pinned K3s release](https://github.com/k3s-io/k3s/releases/tag/v1.36.1%2Bk3s1)
- [Retired community ingress-nginx repository](https://github.com/kubernetes/ingress-nginx)
- [Pinned MinIO security release](https://github.com/minio/minio/releases/tag/RELEASE.2025-10-15T17-29-55Z)
- [Official MySQL container image](https://hub.docker.com/_/mysql)
