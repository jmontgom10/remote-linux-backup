# Version 2 · Implementation roadmap

**Stage 5E.3.1 implemented.** See [benchmark tools](benchmark.md),
[pipeline scheduling](pipeline.md), [staging and recovery](publication.md)
and [read-only planning](planning.md). [Source verification](integrity.md) and the
[SQLite catalog library](database.md) are isolated
from live jobs. See [storage and configuration checks](phase-2.md) for supported
jobs and review commands. Later phases describe planned behavior.
Pulling this checkout does not migrate data or change timers.
For a working installation use the [current guide](../users-guide.md).

| Question | Design reference |
| --- | --- |
| What constitutes a protected version? | [Architecture and state transitions](architecture.md) |
| What happens on failure, deletion, restore or cleanup? | [Operational policies](operations.md) |
| Which fields are valid and how are paths resolved? | [Configuration contract](configuration.md) |
| What does the two-drive setup look like? | [Illustrative TOML](backup.example.toml) |

## Scope and site mapping

A Linux server pulls from one Windows host. Each pair has one primary and
zero or one independently verified local replica. Primary-only pairs receive
the same integrity checks. The design supports multiple pairs and storage
roots. The examples use the current deployment.

| Role | Deployment |
| --- | --- |
| Windows source | `MONTGOMERY-DESK`, dataset `D:\nas-backup` |
| Linux host | `pi-server`, checkout `/home/jordan/apps/linux-backup` |
| Primary | Toshiba HDD mounted at `/mnt/storage-hdd01` |
| Proposed redundant copy | Samsung T7 mounted at `/mnt/storage-ssd01` |
| Development data | `D:\test-backup-data` with separate test directories on each device |

The two drives share a host and USB hub. Independent disks protect against
one disk failing. A shared power fault, host compromise, fire or theft can
still affect both. Keep an offline or off-site copy of irreplaceable data.

## Version and revision policy

[VERSION](../../VERSION) holds the development or release line. Run
`python3 scripts/version.py` on Linux or `py -3 scripts/version.py` on
Windows. Neither command reads backup settings. For example,
`2.0.0-dev+rev.38.g0123456789ab` identifies a development checkout with
38 reachable commits and an illustrative commit ID.

* **Major** changes break the configuration, storage or recovery contract.
  Version 2 introduces multiple storage tables and persistent catalogs.
* **Minor** changes add backward-compatible operator features. A new
  optional report is a minor change. **Patch** changes fix compatible
  behavior. Update VERSION when opening the next line or cutting a release.
  Remove `-dev` and tag the release commit `vMAJOR.MINOR.PATCH` only after
  its acceptance and release criteria pass.
* **Revision** counts commits reachable from HEAD, including the commit
  itself and earlier release lines. A normal commit advances by one, even
  for documentation. A merge can advance by more. No editable counter or
  commit hook is required. Keep main append-only. Counts can coincide on
  branches or change after rebasing, so record the commit ID as well.
* Git metadata is omitted from the numeric release ordering. A shallow
  checkout shows the ID without a count. An export or missing Git shows
  VERSION alone. Uncommitted edits do not advance the count. Check
  `git status --short` before comparing deployments.
* The TOML schema and each SQLite database have independent integer
  format versions. Increment those only for format changes. A checkout
  revision never triggers an automatic data migration.

## Implementation sequence and acceptance gates

| Phase | Deliverable | Minimum evidence before moving on |
| --- | --- | --- |
| 1 | This contract and revision reporting | Example parses, references resolve, checkout versions agree, existing suite passes |
| 2 | Storage resolver and v2 parser | Reject aliases, overlap, wrong UUID, missing mount and shared backing disks before writes |
| 3 | SQLite catalogs and snapshots | Round-trip versions, detect stale copies, recover after interrupted transactions |
| 4 | Source-derived SHA-256 | Detect same-size corruption and source changes without a second SFTP download in PowerShell mode |
| 5A–B | Read-only inventory and planning | Verify local reuse and estimate changes without mutation |
| 5C–D | Serial staging, publication and recovery | Retain predecessors and reuse completed work after forced worker death |
| 5E.1–2 | Scheduling and bounded workers | Simulate heat, pressure, failures and recovery on isolated pairs |
| 5E.3.1 | Benchmark tools | Reproducible fixtures, instrumentation, reports and read-only previews |
| 5E.3.2–3 | Hardware benchmarks | Separate approval for controlled storage and throughput measurements |
| 5F | Service integration | Test the complete service on isolated pairs |
| 6 | Redundant replication | Verify both independent reads against the accepted source digest |
| 7 | History and deletion | Exercise deletion budgets, approvals, divergent histories and expiry |
| 8 | Rolling scrubs | Resume after time limits and expose coverage debt with Windows offline |
| 9 | Recovery | Restore from either healthy disk and block ambiguous repairs |
| 10 | Operator interface | Check 80×24 layout, per-copy status, backlog and coverage warnings |
| 11 | Release preparation and cleanup | Remove obsolete paths and tests, review release numbering and documentation |
| 12 | Acceptance | Fault injection on isolated pairs, restore drill, then separately authorized production rollout |

Follow [AGENTS.md](../../AGENTS.md) for each phase. Use test pairs until a
production operation is explicitly requested. Record measurements for
source hashing, network bytes, independent local reads, thermal throttling
and recovery time before choosing performance targets.
