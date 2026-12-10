# Historical platform release: Silo transition

This chart is based on the historical `helm/home-platform` chart at commit
`5bc0a28`. It is for the existing Pi release only, not new installations. It
keeps the old retained MinIO volume and the historical Gugum resources under
the same Helm release while the workload moves to a separate retained Silo
volume. The current reusable platform chart is `helm/home-platform`.

Before use, compare the installed release manifest with a server-side dry-run:
only the Silo PV and PVC should be added, and only the object-store Deployment's
image, pull policy and claim should change. Any other difference blocks the
upgrade. The Pi directory `/var/lib/platform/silo` must be a new, empty path on
the expected storage node. `migration-values.yaml` is required alongside
`--reuse-values`, because Helm reuses the installed chart's old defaults.

Use `--no-hooks` for this transition: the historical chart also contains MySQL
and credential post-upgrade hooks that are unrelated to this migration. After
the Silo rollout, run only the MinIO provisioning job against the new store and
verify application access. The old volume remains retained and is not a backup
for new Silo writes. Do not upgrade this historical release to the newer chart
until its application resources have undergone the documented Helm ownership
migration. Subsequent maintenance upgrades of this transition chart must keep
`--reuse-values` and preserve the separate Silo PVC.
