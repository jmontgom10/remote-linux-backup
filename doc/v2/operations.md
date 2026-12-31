# Version 2 operational policies

[Design index](README.md) · [Architecture](architecture.md) · [Configuration](configuration.md)

These rules specify the target behavior. Commands, migration tools and timer
changes described here require later implementation.

## When may a job run?

* Installation and migration leave timers disabled. Listing, preview, status
  and diagnostics never arm jobs or clear holds. A safety hold survives
  restarts, upgrades, hostname changes and mount changes. Only an explicit
  operator recovery action after resolving the cause may clear it. No
  scheduled write or repair proceeds while held.
* Manual baseline copy and verification remain separate. Verification may
  update private records but cannot silently repair files, delete user data
  or enable sync. Automatic startup initializes pending pairs with a
  non-deleting copy, verification and required replication. Previously
  complete pairs skip initialization. An existing unrecognized tree requires
  adoption review. Block scheduled removals until every enabled pair has
  a complete baseline.
* Only an explicit scheduling command arms timers. Skip overlapping ticks
  without queueing duplicate runs. Prioritize foreground sync over background
  maintenance at safe boundaries. Changed configuration invalidates pending
  plans, approval tokens and automatic retries.
* Default **strict** policy requires every device of an enabled plan to
  pass preflight before mutation. If a replica disappears mid-operation,
  stop, retain intent and report incomplete redundancy. Never downgrade
  automatically to primary-only. Future degraded operation requires durable
  replication backlog and expiry protection. Schema 2 rejects that option.

## Storage and hardware

1. Match each declared mountpoint and filesystem UUID. Resolve canonical
   paths and reject symlinks, bind aliases, path traversal, overlapping
   directories and unexpected nested mounts. Verify before creating any
   missing pair subdirectories. Do not create a missing mountpoint or
   initialize a disk. Recheck mount identity before publication and removal.
2. Resolve each filesystem through partitions, device mapper, RAID and
   other dependencies to physical disk sets. Primary and replica sets must
   be known and disjoint. Different UUIDs or device names alone are
   insufficient. Reject unknown topology or identity. Check enrollment
   again after reconnect or replacement. Never infer a new target from
   the previous drive letter.
3. Budget free bytes and inodes separately on each device, including
   staging, retention, catalogs and outstanding operations. Preserve the
   configured free-space floor after the estimated peak. A shortfall blocks
   work and raises an alert. Never shorten retention to make room.
4. Retain the independent guard for kernel errors, USB resets, device swaps,
   mount changes and power faults. In Pi mode retain the 75°C cutoff,
   immediate reductions and sustained cooldown. Apply pacing to network
   copies, local replication, hashing, scrubbing and recovery. Benchmark
   each workload separately. SMART sampling remains read-only and respects
   standby. Display the time of the last poll and last usable sample.
5. Use bounded retries for transient transport failures. Retain metadata
   requests of at most 250 paths and 64 KiB encoded, independent worker
   deadlines and two batch retries after 2 and 5 seconds. Retain eligible
   whole-job retries after 1, 5 and 15 minutes. On each restart revalidate
   devices, identities, source and intent. Never automatically retry a
   hardware trip, authorization failure, deletion block or corrupt version.

## Deletion and history

Use the larger of the minimum and the floored percentage of current
primary file count, capped at the configured maximum. Subtract confirmed
one-to-one moves before counting removals. Replacements retain their previous
version and do not count as unmatched deletions. Never interpret an empty,
unreadable or incomplete source as authorization to empty a backup.

For 30 files with the default limits the automatic budget is one. Two
unmatched removals block the pair before any change. Require a new preview
and explicit one-time approval bound to the configuration, inventories,
storage identities and exact removal list. A changed plan voids approval.
Recheck inventories before removal, even after a successful transfer.

Use one UTC generation ID across both disks. Archive prior versions and
their expected digests on both, retaining original relative paths. A version
expires after 30 full days by default, measured from archival. Expire only
committed, reconciled history after a successful run. Hold expiry on unresolved
copy failures, missing devices, blocked deletion plans, quarantine or uncertain
timestamps. Journal expiry per disk and retire version records only after
all required removals and references are resolved.

## Integrity work

| Work | Trigger | Windows needed? | Result |
| --- | --- | --- | --- |
| Baseline | Explicit verify or pending initialization | Yes | Source-derived digest and validated required copies |
| Incremental sync | Configured calendar or explicit single run | Yes | Verify new, moved or changed versions and reconcile paths |
| Local scrub | Independent maintenance calendar | No | Detect unreadable data or changed bytes on each disk |
| Full source reconciliation | Explicit request or optional separate calendar | Yes | Detect source changes missed by metadata and report drift |

Scrub active data and, by default, unexpired history. Select never-checked
versions first, then the oldest successful check per physical device. Give
every device a fair share of the time budget. Rehash locally against the
accepted digest. Only a successful comparison refreshes coverage. A recovered
or replaced device must earn coverage from its own reads.

A 30-day target for 240 GiB requires about 8 GiB per day on each device,
plus history. The 90-minute default is a total wall-clock budget for one
scheduled run. Stop at a safe boundary, persist the cursor and resume
oldest-first. A partial read earns no credit. Flag a file that cannot finish
within the budget for a longer maintenance window. Report over-age bytes,
oldest verification time and estimated coverage shortfall. Do not claim
coverage based solely on elapsed time.

Full source reconciliation reads fresh source digests and checks path sets
independently of local scrubbing. It reports differences for review, does not
publish a new reference on its own and never propagates deletions. A changed
Windows file may be legitimate. Investigate suspicious changes before sync.

## Recovery decisions

| Observation | Default action |
| --- | --- |
| Both required copies match | Record successful observations |
| One corrupt copy and one proven good copy | Stop propagation, quarantine suspect bytes, offer verified repair |
| Both corrupt, or only copy corrupt | Preserve evidence and examine a matching source, history or offline copy |
| Drive missing or UUID changed | Suspend writes and require identification and explicit replacement enrollment |
| Catalog missing, damaged or conflicting | Freeze destructive work and validate the surviving records before rebuilding |
| No trusted expected digest | Require operator review, never choose a winner by date or majority |

Automatic repair defaults off. When explicitly enabled it may repair a
single corrupt file only from a freshly verified surviving local copy with
an unambiguous accepted digest, healthy devices, enough space and no hold.
Stage and verify the repair, preserve the suspect version outside normal
expiry, publish and verify again. A failed quarantine blocks replacement.
Record the incident and outcome. A missing directory or device requires
review regardless of this setting.

Restore into an empty recovery location, select a version from the surviving
catalog, check the restored bytes, and let the operator decide whether to
replace Windows data. A primary-only restore still needs a trusted digest
or an explicit warning about missing provenance.

## Operator visibility

Keep the 80×24 overview and detailed pages. Distinguish intentional single
copy, pending baseline, healthy redundancy, incomplete replication, overdue
scrub, blocked work, corrupt data and safety hold. Report the affected device
and pair, phase, verified counts, bytes reused, effective rate, elapsed time,
phase ETA, thermal duty, last successes and actionable reason. Show progress
in tenths, with separate per-file and whole-phase indicators. A checkmark
requires committed records. Display stale SMART data and stale progress
separately. A heartbeat is not evidence of a completed file.

## Migration and rollback

1. Stop jobs and timers under operator control. Record the existing hold,
   deployed revision, configuration, unit definitions, mount identities,
   paths, inventories, history, `.verified`, `.initializing` and
   `.verify-progress` when present. Preserve recoverable snapshots.
2. Produce a read-only conversion report. Expand legacy relative destinations
   only against their original root, assign stable names and map each
   additional monitored mount explicitly. Do not infer redundancy from a
   monitored drive. Require confirmation of proposed roots and capacity.
3. Build new catalogs alongside the unchanged legacy data. Validate current
   bytes against Windows digests and reuse matching content in place.
   Legacy checkpoint lines describe metadata, so they provide no content
   credit. Hash historical versions locally and label the provenance
   **observed at migration** when no source digest exists.
4. Seed the redundant disk locally and check it against the recorded
   digests. Preserve pre-existing destination content and stop on collisions.
   Perform a restore drill from each required device. Verify both catalogs,
   retained paths, counts and checksums. A failure leaves rollout pending.
5. Switch configurations and service definitions only after explicit
   acceptance. Keep the hold and disabled timers. Before the first v2 write,
   rollback can restore the old checkout, configuration and units. After
   v2 mutations, reconcile or restore a consistent snapshot before allowing
   v1 writes. Never discard newer versions to force a downgrade.
