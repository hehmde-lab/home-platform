# Backup and restore

The single Raspberry Pi and SSD provide no hardware redundancy. `Retain`, separate directories, and MinIO erasure
metadata are not backups.

## Requirements

- Keep at least one encrypted copy on a physically separate device or remote system.
- Create consistent MySQL dumps through `mysqldump`; never copy the live MySQL directory as a logical backup.
- Copy MinIO objects through its S3 API with `mc mirror`; never copy or edit MinIO's internal files while it runs.
- Record the application, database, bucket, timestamp, tool versions, object count, and dump checksum.
- Keep recovery/encryption keys separately from the backup media.
- Test restoration into isolated namespaces at least quarterly and after changing tooling.

## Gugum restore verification

A Gugum recovery test must verify:

- Flyway reports the expected schema version;
- Ukrainian titles and descriptions are byte-preserved;
- database asset records match restored objects and previews;
- signed viewing and downloading work without making the bucket public;
- deleted-memory retention metadata remains correct.

## Safe Gugum MySQL dump on Windows

Do not pipe `mysqldump` through Windows PowerShell into `mysql`; PowerShell can change encoding and corrupt Ukrainian
text. Create the dump inside the shared MySQL pod and copy its bytes with `kubectl cp`:

```powershell
$pod = kubectl get pod -n platform -l app.kubernetes.io/name=mysql -o jsonpath='{.items[0].metadata.name}'
kubectl exec -n platform pod/$pod -- sh -c 'mysqldump -uroot -p"$MYSQL_ROOT_PASSWORD" --databases family_service --single-transaction --routines --events > /tmp/family_service.sql'
kubectl cp "platform/${pod}:/tmp/family_service.sql" .\family_service.sql -c mysql
kubectl exec -n platform pod/$pod -- rm -f /tmp/family_service.sql
```

Store the resulting file only in the selected encrypted off-host backup destination.

## Safe Gugum MySQL restore

Pause Gugum to prevent concurrent writes, copy the dump into the MySQL pod, import it there, remove the temporary
copy, and restart the backend:

```powershell
$pod = kubectl get pod -n platform -l app.kubernetes.io/name=mysql -o jsonpath='{.items[0].metadata.name}'
kubectl scale -n gugum deployment/gugum-backend --replicas=0
kubectl cp .\family_service.sql "platform/${pod}:/tmp/family_service.sql" -c mysql
kubectl exec -n platform pod/$pod -- sh -c 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" < /tmp/family_service.sql'
kubectl exec -n platform pod/$pod -- rm -f /tmp/family_service.sql
kubectl scale -n gugum deployment/gugum-backend --replicas=1
kubectl rollout status -n gugum deployment/gugum-backend --timeout=300s
```

Exact automated backup Jobs, retention periods, encryption tooling, and off-host destinations remain to be selected
before production use.
