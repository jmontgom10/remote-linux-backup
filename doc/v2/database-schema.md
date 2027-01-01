# Catalog schema · Format 3

[API and workflow](database.md) · [Exact SQL and indexes](../../scripts/catalog/schema.py)

All IDs are TEXT. Generate them with `uid()` in production. UTC event
timestamps are INTEGER seconds since the epoch. Source and local file
timestamps are INTEGER nanoseconds, nullable when unavailable. SHA-256
values are 32-byte BLOBs. Boolean flags use integers 0 and 1.

```mermaid
erDiagram
    catalog ||--o| generations : head
    generations ||--o{ generations : parent
    generations ||--o{ versions : accepts
    generations ||--o{ operations : journals
    generations ||--o{ paths : places
    versions ||--o{ paths : identifies
    paths ||--o{ observations : measured
    observations ||--o{ incidents : evidence
    catalog ||..o{ scrub_state : local
```

| Table | Keys and fields |
| --- | --- |
| catalog | singleton PK fixed at 1, unique catalog_id, pair_id, pair_name, role, source_host, source_user, source_root, storage_name, storage_uuid, pair_root, committed_generation FK, created_at |
| generations | generation_id PK, parent_id self FK, kind, state, config_digest, inventory_digest, manifest_digest, replica_required, primary_ack, redundant_ack, started_at, committed_at |
| versions | version_id PK, generation_id FK, size_bytes, sha256, source_created_ns, source_modified_ns, source_changed_ns, provenance, accepted_at |
| paths | path_id PK, version_id FK, relative_path, path_key, location, generation_id FK, archive_generation FK, archived_at, expires_at, source_created_ns, source_modified_ns, source_changed_ns, source_identity |
| observations | observation_id PK, (path_id, version_id) FK, observed_sha256, device_id, inode, size_bytes, mtime_ns, ctime_ns, checked_at, check_type, outcome, error, mapping_generation FK |
| operations | operation_id PK, generation_id FK, kind, old_version_id FK, new_version_id candidate, source_path, target_path, staging_path, phase, source_identity JSON text, expected_digest, attempt_count, last_error, created_at, updated_at |
| scrub_state | scope PK per current/history, sweep_id, cursor, started_at, last_run_at, last_completed_at, files_checked, bytes_checked, bytes_deferred, last_error |
| incidents | incident_id PK, (path_id, version_id) FK, observation_id FK, kind, state, quarantine_path, recovery_source, detected_at, resolved_at, resolution |

## Logical records

Each generation has at most one parent. Only one pending generation can
exist at a time. A local commit sets its role's acknowledgement and updates
the catalog pointer atomically. The manifest hashes ordered path and version
records, including archive times and source evidence. It excludes local
inode numbers, verification timestamps and other device-specific fields.
The operation's proposed version may precede acceptance, so publication
checks its ID and optional expected digest instead of using an immediate FK.

Example after replacing a photo in generation B:

| Path ID | Version | Relative path | Location | Archive generation |
| --- | --- | --- | --- | --- |
| p1 | v1 | album/a.jpg | history | B |
| p2 | v2 | album/a.jpg | current | — |

Canonical keys use NFC normalization and case folding. Current keys are
unique. History keys are unique within an archive generation. A collision
requires review. The digest and size index narrows move candidates, with no
uniqueness requirement. Accepted versions reject edits and deletion.
SOURCE_WINDOWS (direct executable), SOURCE_POWERSHELL and SOURCE_SFTP
denote independent source evidence. The latest
source snapshot lives on the path. Its source_identity joins the Windows
volume serial and file ID. Call records.remember after a move, placement or
metadata refresh. Refreshing a path preserves the original accepted version
and requires a current local observation. Missing stamps force comparison.

## Physical evidence

Observations belong to one mapping generation. A newer failure blocks a
healthy result even when an older success exists. Keep the most recent
success and all incident evidence. Index attempts and successful coverage
by path and time. The oldest successful reads sort after never-checked
files. A cursor tracks progress independently for history and current data.
Only a full read earns credit. Incidents go from open to quarantined and
then repaired, or to reviewed after an operator decision. A reviewed
failure still requires good evidence before further publication.

Format 3 compares the stored SQL definitions of tables, indexes and
triggers with a fresh in-memory schema on open. Even an otherwise readable
database missing the immutability trigger fails this check. Publication
also rejects a new accepted version with no corresponding path.

Indexes also cover version placements, history expiry, unfinished operations and unresolved
incidents. Completed operations and incident records remain available for
diagnostics. No automatic pruning or expiry runs in Phase 3.
