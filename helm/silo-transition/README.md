# Historical platform release: Silo transition

This chart is based on the historical `helm/home-platform` chart at commit
`5bc0a28`. It is for the existing Pi release only, not new installations. It
keeps the historical Gugum resources under the same Helm release while using
the separate retained Silo volume. The retired MinIO PV and PVC were removed
after their disposable bucket was emptied via the MinIO API; the local Retain
volume directory may still contain internal metadata. The current reusable
platform chart is `helm/home-platform`.

Before use, compare the installed release manifest with a server-side dry-run:
the rendered resources must match the installed release; any unexpected
addition, removal, or modification blocks the upgrade. The active Silo PV
uses `/var/lib/platform/silo` on the expected storage node. `migration-values.yaml` is required alongside
`--reuse-values`, because Helm reuses the installed chart's old defaults.

Use `--no-hooks` for this transition: the historical chart also contains MySQL
and credential post-upgrade hooks that are unrelated to this migration. After
the Silo rollout, run only the MinIO provisioning job against the new store and
verify application access. The old MinIO local directory is not a backup for
Silo writes. Do not upgrade this historical release to the newer chart
until its application resources have undergone the documented Helm ownership
migration. Subsequent maintenance upgrades of this transition chart must keep
`--reuse-values` and preserve the separate Silo PVC.
