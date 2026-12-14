# Backup and recovery

**Planned** — The charts retain local volumes. They do not create scheduled
backups or off-host copies. The schedule, retention periods, encryption tool
and destination remain open. Verify recovery before destructive changes.

The platform operator owns encrypted off-host copies, access controls and
recovery drills. Each application team identifies its data, explains how to
pause writes and verifies the restored service.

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
   service and `recovery` alias point only to isolated services.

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
