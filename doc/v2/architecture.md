# Version 2 architecture

[Design index](README.md) · [Policies](operations.md) · [TOML](configuration.md)

## Data ownership

Windows is authoritative for the desired current paths and new file content.
An accepted version has a fixed source SHA-256 digest. Both local copies must
match that digest independently. Agreement between two disks alone cannot
establish correctness. Once accepted, a version's expected digest is immutable.
A later source edit creates a new version. A scrub never replaces the expected
digest with the value it just observed.

```mermaid
flowchart LR
    W[Windows source] -->|SFTP file bytes| P[Primary staging]
    W -->|Source SHA-256| E[Expected version]
    P -->|Local read and hash| A{Matches expected?}
    E --> A
    A -->|Yes| C[Primary current]
    C -->|Local copy if configured| R[Replica staging]
    R -->|Local read and hash| B{Matches expected?}
    E --> B
    B -->|Yes| D[Replica current]
    A -->|No| Q[Hold and preserve evidence]
    B -->|No| Q
```

## Components and boundaries

1. **Planner.** Parse and validate the complete configuration. Resolve each
   absolute target to a declared storage root and a verified physical device
   set. Bind the plan to the configuration digest, source identity, pair name,
   storage identities and current mount instances.
2. **Supervisor.** Serialize writers across timers, manual commands,
   replication, recovery and maintenance. Acquire the global lock first,
   then pair and device locks in stable name order. Retain kernel, mount,
   power and thermal checks throughout work and backoff. Limit service
   write access to configured roots and private state. Keep SMART sampling
   isolated and the dashboard read-only.
3. **Inventory and change detector.** Compare complete inventories against
   accepted paths and file identities. PowerShell-enabled accounts provide
   Windows creation, change and write times and size. Record local device,
   inode, size, mtime and ctime. Recheck metadata after each read. Treat
   inaccessible paths, duplicate normalized names and incomplete listings
   as failed inventory. Never infer a deletion from a failed read.
4. **Content and replication workers.** Pull a changed version over SFTP
   once. Compute its source SHA-256 independently on Windows. Reuse bounded
   SSH batches, validated indexed replies and deadlines. With SFTP-only
   access, compute the reference digest from a separate source read on Linux.
   This costs additional network traffic. Always hash the staged file on
   its destination filesystem after writing it. Copy verified primary bytes
   locally to the redundant volume and independently hash that staged file.
5. **Catalog and recovery coordinator.** Record intent before filesystem
   changes. Reconcile unfinished work under locks before planning more work.
   Each disk must retain enough information to validate a restore by itself.
6. **Scheduler and observer.** Keep sync, local scrubbing and optional
   full source reconciliation independent. Publish a small atomic status
   snapshot instead of walking backup trees from the dashboard.

## Disk layout and catalog

Each configured destination and redundant path is a pair directory with
the same logical layout. The relative path `Photos/a.jpg` is resolved
against that pair's `current/` or a specific history generation. A path
is never looked up relative to the server's working directory.

```text
<pair directory>/
  current/                         published current files
  history/<UTC generation>/        retained versions by original path
  .backup/
    integrity.sqlite3              private catalog for this copy
    staging/<operation-id>/        unpublished files on this filesystem
    quarantine/<incident-id>/      suspect files excluded from expiry
```

The service account owns private state. Exclude it from Samba write
access, source inventories and restore selections. SQLite uses local locking,
foreign keys, durable commits and an explicit schema version. Back up a live
catalog with the SQLite backup API under coordination. Copying a live database
file can omit pending transactions. Keep a consistent snapshot before upgrades.

| Logical record | Required identity and information |
| --- | --- |
| Pair binding | Stable pair ID, Windows host, account and source, role, storage name, UUID, catalog format and accepted generation |
| Version | Stable version ID, pair, source identity snapshot, size, expected SHA-256, provenance, acceptance time |
| Path | Pair, relative path, version ID, current or historical generation, archive and expiry times |
| Copy observation | Version ID, storage ID, observed digest, file identity, verified time, outcome and last scrub time |
| Operation | Unique ID, kind, old and new version IDs, source and target paths, generation, phase, retry state and last error |
| Coverage | Device, pair, sweep cursor, last successful check, bytes due and deferred work |

Enforce one live version per pair and path. Index digest plus size for
move candidates and last successful check for scrub selection. Multiple
identical files may share a digest. Each retains its own path and history.
Never use a digest alone to identify which duplicate was moved.

The two catalogs hold the same committed version and path records and
their own copy observations. Replicate logical changes with idempotent
operation IDs. Track each disk's commit acknowledgement. A coordinator
may cache status on the Linux system volume, but losing that cache must
not destroy recovery information. Missing, inconsistent or damaged catalogs
require reconciliation before deletion, expiry or repair.

## Write protocol and crash recovery

The [Stages 5C and 5D library](publication.md) implements the primary-only
portion of this protocol. Its five local journal phases plus actual file
locations determine restart actions. The following diagram describes the
eventual multi-device workflow.

The state machine below applies to one source version. A primary-only pair
skips the two replica states. A complete pair also requires a successful
inventory reconciliation and no outstanding operations.

```text
PENDING -> COPYING -> PRIMARY_VERIFIED -> REPLICATING
                           |                    |
                           |             REDUNDANT_VERIFIED
                           |                    |
                           +----> COMPLETE <----+
                                     |
                                  ARCHIVED

Any step -> FAILED (retry after cause is addressed)
Mismatch -> CORRUPT (preserve evidence and block propagation)
```

1. Record intent and expected source identity. Read the source digest and
   transfer to a unique staging file. Check the source identity around both
   operations. On change, discard the candidate from the plan and retry
   after the source stabilizes. Never mark the old version corrupt solely
   because Windows changed.
2. Flush and close staging. Read it independently and compare with the
   expected digest. Log the result. Preserve any displaced version in a
   unique history generation before publishing. Use a journaled local
   rename or a verified archive copy. Do not share writable data between
   history and current. Atomically
   replace the current path, sync affected directories and record publication.
3. Replicate only from a validated primary version. Repeat the stage,
   verify, retain and publish sequence independently on the redundant disk.
   If a local copy fails, keep the last good redundant version recoverable.
   Never turn a mismatch into a new accepted digest.
4. Commit the generation when every required disk acknowledges it and
   inventories reconcile. Never imply that one SQLite transaction can make
   two filesystems atomic. A crash between publishes leaves an explicit
   incomplete operation. On restart inspect staging, current and history
   against the recorded IDs and hashes. Finish a proven step once, retry
   missing work, or stop for review on contradictory evidence.

Revalidate completed work after interruption. A partial file may restart
from byte zero. Already verified versions remain eligible for reuse only
while their identity and provenance still match. Calculate ETA from new
work in this invocation. Report reused bytes separately. The [read-only planner](planning.md) accepts current catalogs only.

## Incremental and exceptional paths

* **Unchanged.** Reuse a valid version when available metadata agrees.
  This is a performance optimization. Metadata alone cannot detect every
  source edit or latent disk error. See [scrubbing and reconciliation](operations.md#integrity-work).
* **Move or rename.** Match old-only and new-only entries by size and
  confirmed content. Check each participating local file against the
  expected digest before reuse. Map duplicates one to one. Rename within
  each filesystem without overwriting a conflicting path. Update both
  path maps and local identity stamps. Cross-pair moves use independent
  copy and deletion rules.
* **Delete.** Apply the [deletion policy](operations.md#deletion-and-history)
  to unmatched paths. Journal the archive move and its version on each
  required device. Preserve partial operations until both histories agree.
* **Changed destination.** Unexplained local mutations trigger an integrity
  check and potential quarantine. Never silently treat an edited backup
  as a source or propagate it to the other disk.
