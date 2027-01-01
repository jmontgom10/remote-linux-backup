# Catalog failure and recovery

[Library guide](database.md) · [Operational policies](operations.md)

Keep the safety hold in place. Stop writes on missing, damaged, stale or
conflicting catalogs. Preserve the database, rollback journal, staging,
history and quarantine. Never create a blank replacement over existing data.

## Interrupted work

SQLite uses DELETE journaling, FULL synchronous mode, a five-second busy
timeout and foreign keys. A process death rolls back incomplete local SQL
on normal writable reopen. A read-only open may fail if journal recovery
is needed. Preserve evidence and arrange controlled recovery under locks.

| Last evidence | Required review |
| --- | --- |
| Pending intent | Check whether the filesystem change happened before its journal update |
| Copying | Inspect staging, discard no evidence automatically and recheck source identity |
| Verified | Confirm the same bytes and destination identity before publishing |
| Published | Check current and history against expected IDs before recording completion |
| Complete operation, pending generation | Reconstruct the logical publication only after checking the whole inventory |
| One local generation ahead | Reconcile incomplete work with its peer. Never advance the stale catalog by copying its sibling |
| Same local commits, one acknowledgement missing | Recheck bindings and manifests, then replay acknowledgement under locks |
| Conflicting logical records or failed comparison | Freeze destructive work and investigate |

Copy, replication and repair progress through pending, copying, verified,
published and complete. Moves, archive and expiry skip copying. Verification
skips copying and publication. Errors keep the last proven phase. Operation
replay must use identical intent. The worker must revalidate the plan and
devices before any retry. No automated filesystem replay runs in Phase 3.

## Snapshots and upgrades

Use `migrations.snapshot(db, new_absolute_path)` on an idle, locked catalog.
It creates a new private file with SQLite's backup API and checks it. Keep
a separate protected snapshot per device. Preserve originals if checks fail.
A failed attempt may leave an unusable output. Always choose a new path.

Format 2 uses application ID LBKP and PRAGMA user_version 2. Software and
TOML revisions do not trigger migration. Future reviewed upgrade steps
must run sequentially under the application lock. The migration helper
takes a checked snapshot first, then applies SQL and version changes in one
transaction, checking integrity and foreign keys after each step. Never use
executescript or commit inside a step. The explicit library helper
`migrations.upgrade_one(db, snapshot_path)` takes a locked idle format 1
connection, snapshots it and rebuilds the versions constraint to allow
SOURCE_WINDOWS. It rechecks references before commit and reenables foreign
keys even after rollback. No command runs it automatically. This upgrade
does not import v1 backup checkpoints.

After a failure check the original and snapshot separately. A snapshot may
predate published files. Reconcile the actual files before resuming writes.
For a single surviving disk, inspect its bindings, committed paths, pending
operations and expected digests. Verify recovered bytes in an empty recovery
directory. Matching catalogs alone do not prove the files are healthy.
