# Phase 2 · Configure multiple storage devices

Use a private copy of the [schema 2 template](backup.example.toml) outside
the checkout. Replace the example identities, paths and UUIDs. Enable only
the pairs intended for review. Keep the active service file unchanged.

    python3 scripts/config.py doc/v2/backup.example.toml
    python3 scripts/config.py "$HOME/backup-v2-review.toml" --live

The disabled example reports a valid review-only configuration. The live
check verifies the selected mounts. Neither command connects to Windows.
Use [backup-plan](planning.md) for an actual source inventory.

1. Give each writable filesystem its own named `[[storage]]` table. Check
   `findmnt -o TARGET,UUID,FSTYPE` on the server. Set the mount and a dedicated
   root strictly beneath it. Use only letters, digits, slash, dot, dash and
   underscore in these two paths for systemd. Remove a device from
   `monitor.extra` when promoting it to storage.
2. Set each pair's absolute destination below one declared root. For example,
   keep photos under the HDD root and put notes under the SSD root. Never
   include `current` or `history` in the destination. All pair directories,
   including disabled and redundant targets, must be disjoint. Keep names
   stable because approval markers bind the source, pair, target and device.
3. Repeat validation after editing. Static checks cover types, defaults,
   schedules (using systemd-analyze), existing path components and ownership.
   Live checks require at least one enabled pair. They check local SSH files,
   enrolled mounts and UUIDs, including guard-only devices. Disabled pairs
   alone never enroll a drive. Authentication and transfer permissions still
   need separate testing.

## What can run now

New primary-only layouts use the existing copy and verification engine.
Set `[scrub]` to `enabled = false` explicitly (the schema defaults to true),
keep automatic repair off and omit `redundant` from enabled pairs to run jobs.
With a full check calendar the existing periodic audit runs separately.
Without it the existing every-sync checks remain in effect. Persistent
incremental hashes, replication and rolling scrubs are later phases. Validating a
redundant mapping leaves the second device unchanged.

Do not replace an existing installation's configuration with a draft.
Conflicting identities and unrecognized populated mirrors block initialization.
For fresh setups, installation creates missing storage roots after preflight
and grants systemd write access to the enrolled roots. Reinstall with jobs
stopped after changing roots or mounts. Pair directories are created on demand.

## How storage checks work

`storage_plan.py` resolves each target to one storage table. `storage_checks.py`
joins findmnt and lsblk by kernel device number and follows backing disks,
including multiple parents. Primary and redundant storage for one pair
must have disjoint disk identities. Two partitions on one disk fail this test.
Live checks support ext2/3/4 and XFS with identifiable block devices.
Unknown backing, duplicate mounts and unexpected mounts crossing a root
block the plan. The guard rechecks devices during work.

Each active filesystem must be writable with free space and available
inodes. The engine budgets incoming new and metadata-changed file sizes
above `minimum_free_gib` (default zero) on the receiving filesystem before
transfer. This estimate cannot reserve space against concurrent writers.
After a failure, inspect the reported target and repeat the live check
before considering a restart.
