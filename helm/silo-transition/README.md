# Historical platform release: Silo transition

This chart is based on the historical `helm/home-platform` chart at commit
`5bc0a28`. It is for the existing Pi release only, not new installations. It
keeps the historical Gugum resources under the same Helm release while using
the retained Silo volume. The previously retired object-store PV and PVC were
removed after the disposable bucket was emptied through the object-storage API;
its former Retain directory may still contain internal metadata. The current reusable
platform chart is `helm/home-platform`.

Before use, compare the installed release manifest with a server-side dry-run:
the rendered resources must match the installed release; any unexpected
addition, removal, or modification blocks the upgrade. The active Silo PV
uses `/var/lib/platform/silo` on the expected storage node. The Silo rename
requires `silo-rename-values.yaml` alongside `--reuse-values` to override old
release values. The older `migration-values.yaml` records the prior transition
and alone does not select the renamed settings.

Use `--no-hooks` for this transition: the historical chart also contains MySQL
and credential post-upgrade hooks that are unrelated to this migration. After
the Silo rollout, run only the Silo provisioning job and verify application
access. Stage service DNS and Secret-key compatibility while old applications
are running; copy existing credential values into the renamed keys without
printing or rotating them. Scale down the old deployment and wait for its pod
to terminate before starting the renamed deployment on the same volume. Do not
upgrade this historical release to the newer chart
until its application resources have undergone the documented Helm ownership
migration. Subsequent maintenance upgrades of this transition chart must keep
`--reuse-values` and preserve the separate Silo PVC.
