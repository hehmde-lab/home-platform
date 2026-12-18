# Backup and recovery

An enrolled USB disk receives encrypted incremental backups at **00:30 UTC**,
on connection and on demand from Atlas. The default installation leaves backup
disabled. Off-site replication and alerts remain operator responsibilities.

The platform operator owns encrypted off-host copies, access controls and
recovery drills. Each application team identifies its data, explains how to
pause writes and verifies the restored service.

## Enroll a removable disk

Use the managed single-node ARM64 Debian 13 installation with SQLite K3s, the
standard PostgreSQL and Silo services, operator credentials and a dedicated
USB disk. Copy the complete [scripts directory](../../scripts). Confirm
the intended drive's model, serial, exact size, USB transport and stable
whole-disk link. Check SMART health and power stability before relying on it.

```bash
lsblk -b -o NAME,MODEL,SERIAL,TRAN,SIZE,TYPE,FSTYPE,MOUNTPOINTS
ls -l /dev/disk/by-id/
findmnt /
```

**One-time destructive operation.** Preserve any required data elsewhere and
unmount the target partitions. Replace both example identifiers and the byte
count below with the independently verified values. This erases the partition
table and dedicates the whole disk to backup. It does not securely sanitize
old data. Never select the system or application disk.

```bash
sudo bash scripts/init-server.sh \
  --backup-drive /dev/disk/by-id/usb-EXAMPLE \
  --confirm-backup-wipe usb-EXAMPLE:1000000000000
```

The initializer refuses mounted, active, read-only and previously enrolled
storage. It creates LUKS2, ext4 and a Restic v2 repository. **Immediately
store a protected offline copy of /etc/home-platform/backup**, including
`drive.json`, `luks-key` and `restic-password`. Loss of those keys can make
the disk unreadable. The host retains an unattended unlock key. An attacker
with root on the Pi can read or destroy a connected backup. Keep an
independent encrypted copy off-site.

Run subsequent initialization without drive arguments, even when unplugged.
After partial enrollment, preserve the configuration directory and inspect
the disk and keys before recovery. Never delete the directory to retry a wipe.

## Install or upgrade the exporter

1. On an existing platform, verify an independent backup and rehearse recovery
   before upgrading. Use the [manual procedure](#capture-a-consistent-recovery-point)
   if the scheduled backup is unavailable.
2. With no active backup, follow the [platform upgrade procedure](../platform-chart.md).
   Check that the host Helm login and `platform/ghcr-pull` can read the private backup package and
   that the root-only files `POSTGRES_PASSWORD`, `MINIO_ROOT_USER` and
   `MINIO_ROOT_PASSWORD` in `/root/home-platform-credentials` match the
   current service credentials. Keep them synchronized during rotation.
   On an existing configured gateway run
   `sudo bash scripts/setup-home-platform.sh --platform-only` from the updated
   checkout. For a fresh installation follow [normal setup](debian-bootstrap.md).
   An enrolled disk can be disconnected during the upgrade. Setup runs
   `init-server.sh` to update the host scripts, watcher and drive trigger,
   then upgrades the chart and checks the live exporter image and CronJob.
   When upgrading from a release without the exporter template, complete
   both stages before requesting another backup.
   Enrollment, keys, the Restic repository and prior snapshots survive.
3. Check `sudo k3s kubectl -n platform get podtemplate home-platform-backup-export`.
   Connect the drive or use Atlas **Run now**. Inspect the Job and the host
   journal, then restore and compare the new recovery point in isolation.
   On failure retain the disk and keys. Use the paired previous scripts and
   chart for rollback. Never repeat disk enrollment to repair an upgrade.

The export protocol is versioned. Setup resolves `ghcr.io/hehmde-lab/home-platform/backup:latest`
once per run. The PodTemplate keeps that digest until the next upgrade.
The host validates positive retention counts and checks the approved repository
and digest format before sending credentials. Direct Helm installs with backup
enabled must supply a digest. Managed setup supplies it automatically.

Older setup versions saved the chart's default digest as `backup.image`.
When it matches the original chart, setup resumes tracking `latest`. A different
saved digest remains pinned. To keep a specific build, set `backup.image` to
its full digest reference. Setup preserves the schedule and retention settings.
An enrolled host uses these defaults.

```yaml
backup:
  enabled: true
  schedule: "30 0 * * *"
  retention: { daily: 14, weekly: 8, monthly: 6 }
```

## Run and monitor

Managed setup detects the enrollment marker even when unplugged. It installs
the CronJob and admission guard before granting the protected Atlas runner
permission to submit the exact Job template. Open Atlas as administrator,
select **Backup** under **Storage** and choose **Run now**. A disk already attached
during installation can be started this way. Connecting the enrolled disk
requests a fresh Job, including when the USB bridge initially reports no media.
When unlocking the drive generates another device event, the attach service
skips it while the volume lock is held. The watcher serializes Jobs that
were already submitted. If you connected the disk during host setup, check
for a successful Job afterward and use **Run now** if needed.

**Backup** shows the last reported drive status, temperature and disk space.
The watcher checks device links without waking the disk and reports changes
or refreshes the reading every ten minutes. **Connected** includes standby.
Atlas shows **Unknown** if the watcher has not reported for 15 minutes.
The host samples used and available filesystem space
and, where supported, SMART temperature before unmounting. These samples keep
their own timestamps across disconnections and failed readings. Check the
latest successful run separately.

For existing installs, update both Atlas and the [host scripts](#install-or-upgrade-the-exporter).
Until the watcher reports, readings may be unavailable. Space and temperature
require a backup with the disk mounted.

```bash
sudo k3s kubectl -n home-platform-backup get cronjob,jobs,pods
sudo k3s kubectl -n platform get pods -l app.kubernetes.io/name=home-platform-backup-export
sudo journalctl -u home-platform-backup-watch -u home-platform-backup-attach -n 50
sudo systemctl status home-platform-backup-watch
```

The request Pod has no API token, data volumes or network access. The watcher
checks the controller identities and template, runs one fixed host operation
and reports the result through a Pod annotation. Missing media fails the Job
with `drive-disconnected`. There is no fallback to the system disk. Check
the last **successful** time after reconnecting. The recovery gap grows while
the disk is absent. The systemd service uses low CPU and idle I/O priority.
It checks SMART and requests 30-minute standby during runs where supported.
Review warnings for bridges without ATA passthrough. Disk use of 80% warns
and 90% blocks starting a backup. Plan migration before reaching this limit.

Wait for success and confirm no queued or running Job before disconnecting.
A deleted, failed or expired Job does not prove the host operation stopped.
Check the journal and confirm `/dev/mapper/home-platform-backup` is closed.
The watcher has a private mount namespace, so checking host mounts alone
is insufficient. After an interruption, inspect stale locks, staging
directories and pending snapshots before retrying. Never force unmount
or remove a repository lock while work is active.

The host waits for the temporary exporter Pod to disappear before marking
the snapshot complete. If the cluster blocks the node's final deletion, the
host finishes deletion only for the same Pod UID in a terminal phase. The
next run checks for abandoned exporter Pods before starting a new one.

## Capture and retention

The host checks the enrolled device, LUKS UUID and repository ID. It launches
one temporary non-root Pod in `platform` from the protected export PodTemplate.
Only administrator groups can manage the template or connect to the exporter.
Keep these rights restricted. The host checks the Pod UID, image and security
settings before sending the managed PostgreSQL and Silo administrator credentials
on a private exec stream. This exporter is privileged with respect to both
data services. Never enable debug logging of its stdin, stdout or environment.
The Pod has a read-only root, no Kubernetes token or host mounts and egress
rules for PostgreSQL and Silo only. Check effective network isolation on rollout.

The exporter streams PostgreSQL globals and custom dumps of non-template
databases. It validates each dump with pg_restore and sends a SHA-256 checksum.
The host checks the stream and snapshots SQLite through the online backup API
with an integrity check. K3s state
includes Helm releases, application Secrets and identity configuration.
Matching token and encryption files, host K3s settings, operator credentials
and a release list accompany the snapshot.

For current Silo objects the exporter performs list, HEAD and conditional
GET operations on the cluster service. The host requests bytes from the
same stream as Restic reads them. A temporary read-only FUSE view maps each
object to a stable opaque filename. The manifest preserves its bucket, key,
length, ETag and selected HTTP metadata. Restic reuses unchanged data and
compresses new chunks automatically. Only exports, scratch space and the
repository consume backup disk space. Allow for database growth and pruning.
The host requests deletion of the temporary Pod by UID before marking the
snapshot complete. The next locked run cleans up abandoned exporter Pods.

Scheduled capture leaves applications online. A change between the two S3
inventories bracketing database capture fails the run. This check cannot
provide a transaction spanning multiple services. Pause writers for the
[consistent maintenance workflow](#capture-a-consistent-recovery-point).
Recreate managed bucket policies, IAM and quotas through application
provisioning. Preserve custom policies, object version history, nonstandard
host networking and any other databases outside this workflow separately.

Only snapshots tagged `platform-complete` have passed the object inventory
check. Never restore a `platform-pending` point as a verified backup. On the
first run and every seven days of elapsed time at the next successful capture,
Restic checks the repository and reads a rotating quarter of data before
keeping 14 daily, 8 weekly and 6 monthly points. A failed check blocks pruning.
Unexpected database or bucket loss or a drop of more than half the objects
in any bucket stops capture. Investigate first. For an intentional removal,
verify a separate copy, stop further writes and have the operator tag the
last complete snapshot with `restic tag --add reviewed-removal SNAPSHOT_ID`
in the unlocked repository. This exempts the next capture from **all** loss
checks until a new point succeeds and preserves the tagged point during
retention. Remove the exception immediately if the replacement run fails.

## Extract an automated recovery point

Use an isolated recovery machine and an encrypted, empty destination. With
the offline keys and a read-only copy of the disk, verify the UUID in
`drive.json` before opening it. Set `DEVICE`, `KEYS`, `MOUNT` and `DEST`
to the verified disk, key directory, empty mountpoint and destination.

```bash
set -eu
umask 077
cryptsetup open --readonly --key-file "${KEYS:?}/luks-key" "${DEVICE:?}" recovery
mount -o ro,noload,nodev,nosuid,noexec /dev/mapper/recovery "${MOUNT:?}"
export RESTIC_REPOSITORY="$MOUNT/restic" RESTIC_PASSWORD_FILE="$KEYS/restic-password"
restic --no-lock snapshots --tag platform-complete
restic --no-lock restore "${SNAPSHOT_ID:?choose a complete snapshot}" --target "${DEST:?}" --verify
(cd "$DEST/export" && sha256sum -c --quiet SHA256SUMS)
umount "$MOUNT"
cryptsetup close recovery
```

Use `export/manifest.json` to match each entry of `objects` to a file in
`objects/<entry-name>`. Check its size and upload through the isolated S3
API with the recorded bucket, original key and headers. Never mirror the
opaque filenames directly. Restore globals and the matching database dumps
from `export/postgres` with the expected roles and ownership. For cluster
recovery place the SQLite copy in a clean K3s datastore with its matching
token and encryption configuration before starting the isolated server.
Do not reuse stale WAL files. The restored cluster includes a temporary
exporter Pod and the original request. Keep the host watcher disabled,
suspend the restored schedule and remove stale export Pods and backup Jobs
in isolation before enabling any integration. Follow the [drill](#rehearse-recovery) below
before relying on the first backup and after changing tools.

## What to preserve together

| Data | Recovery material |
| --- | --- |
| Applications | One PostgreSQL custom-format dump per database, matching Silo objects, bucket policies and quotas, database roles and grants, app Secrets, migrations and release versions |
| Authentik | Its `authentik` database, secret key, installation identity, `platform-authentik` and reconciler Secrets, immutable `platform-bootstrap` identity and application copies |
| Server | Protected `/root/home-platform-credentials`, matching administrator Secrets, Helm values and versions, operator credentials and network configuration |
| K3s | Consistent datastore backup, matching server configuration, `/var/lib/rancher/k3s/server/token` and `/var/lib/rancher/k3s/server/cred/encryption-config.json` |

Check the actual K3s datastore type. Follow the [K3s backup procedure](https://docs.k3s.io/datastore/backup-restore)
for SQLite, embedded etcd or an external datastore. A cluster snapshot
excludes the application volumes. Keep matching keys for every retained
snapshot, especially across [encryption key rotation](https://docs.k3s.io/cli/secrets-encrypt).
K3s Secret encryption does not protect exported data or host files.

## Capture a consistent recovery point

1. Record the UTC timestamp, database, bucket, schema version, release
   revisions and tool versions. Pause writes, including workers and direct
   uploads. Keep them paused through both database and object capture.
2. Export through PostgreSQL and the Silo S3 API. Never copy live data
   directories. A database dump omits cluster roles and Kubernetes Secrets.
   Save these separately through the protected backup process.
3. Compare object counts and total bytes. Preserve checksums and a recovery
   manifest. Resume writes after verifying the paired export. Keep at least
   one encrypted copy on a different device or remote system, with decryption
   keys held separately. Verify that copy can be read.

### Manual export example

Use a trusted machine with PostgreSQL client tools compatible with the
server. Configure the `backup` PostgreSQL service and `source` S3 alias
privately with scoped access. Use a new directory on encrypted storage.

```bash
set -eu
umask 077
cd "${ENCRYPTED_STAGING:?choose encrypted staging}"
point="$(date -u +%Y%m%dT%H%M%SZ)-example-app"
mkdir "$point"
cd "$point"
PGSERVICE=backup pg_dump -Fc -d example_app -f example_app.dump
PGSERVICE=backup pg_dump -Fc -d authentik -f authentik.dump
pg_restore --list example_app.dump >/dev/null
pg_restore --list authentik.dump >/dev/null
mc mirror source/example-app-media ./objects
mc du source/example-app-media
find example_app.dump authentik.dump objects -type f -exec sha256sum {} + > SHA256SUMS
sha256sum --check --quiet SHA256SUMS
```

Repeat for each database and bucket with its own authorized account.
A mirror captures current objects only. Use a version-aware export if history
matters. Preserve dump bytes during transfer. Treat a failed command or
mismatch as an incomplete recovery point.

## Rehearse recovery

At least quarterly and after changing tooling, restore an off-host copy to
an isolated environment. Use independent storage and endpoints. Prevent
the restored services from joining the production tailnet or contacting
production databases and buckets.

1. Decrypt and verify the copy. For cluster recovery, restore the K3s
   datastore with the matching keys and configuration. Confirm Secrets
   are readable without logging them. Keep writers and integrations paused.
2. Recreate the expected roles, empty databases, private buckets, policies
   and quotas. Check ownership and grants. Confirm the `restore` PostgreSQL
   service and `recovery` alias point only to isolated services. These
   commands apply to the manual export layout above.

   ```bash
   sha256sum --check --quiet SHA256SUMS
   PGSERVICE=restore pg_restore --exit-on-error -d authentik authentik.dump
   PGSERVICE=restore pg_restore --exit-on-error -d example_app example_app.dump
   mc mirror ./objects recovery/example-app-media
   mc du recovery/example-app-media
   ```

3. Restore the matching identity and application Secrets. Verify administrator
   UID, MFA, membership and sign-in. Confirm schema versions, grants, row
   counts, non-ASCII text, object checksums and database references. Test
   signed transfers and denial of unauthorized access.
4. Record recovery time, data gaps and failures. For real recovery, keep
   the original data intact until the operator and app owner verify the
   replacement and approve returning traffic.
