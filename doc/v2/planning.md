# Stages 5A and 5B · Preview an incremental backup

Use the Linux checkout. No service installation is necessary. This command
never stages, publishes, moves, archives, deletes, acknowledges a generation
or clears the safety hold. It reads metadata over SFTP. Windows hash methods
can read candidate files remotely and the server reads local reuse candidates.
A large reorganization can therefore take time even with zero network payload.

## Try the photos dataset

1. Prepare a private copy of [the template](backup.example.toml) outside Git.
   Use your Windows account, SSH key, known-hosts file and actual disk UUIDs.
   Set only the photos pair enabled. For a primary-only review omit its
   redundant key. Keep the source at `D:\test-backup-data\photos` and select a
   fresh destination under the primary root such as
   `/mnt/storage-hdd01/backups/MONTGOMERY-DESK/test-backup-data/photos-preview-5ab`.
   Choose the [Windows provider](integrity.md) or PowerShell. No folder
   creation or baseline enrollment is needed.
2. Run from the checkout on the server.

       python3 scripts/config.py "$HOME/backup-v2-review.toml" --live
       ./scripts/backup-plan --config "$HOME/backup-v2-review.toml" --pair photos --details

3. For an empty target, expect NEW for each source file and no proposed
   removals. A safety hold remains visible and returns exit 2. The directory
   remains absent. Omit --details for a summary. Omit --pair to review all
   enabled pairs. The default configuration is the checkout's backup.toml.
   The installer links backup-plan on the next installation.

| Exit | Meaning |
| --- | --- |
| 0 | Complete advisory preview with no detected blockers |
| 1 | No reliable plan, for example invalid configuration, changed inventory or failed read |
| 2 | Preview available but blocked, for example a hold, deletion excess, incomplete pair selection or insufficient capacity |

Use only schema 2 and catalog format 3. An absent or empty pair root can
describe an initial baseline. An existing nonempty tree without an enrolled
catalog requires investigation. Keep production data intact. The planner
neither converts older formats nor uses their receipts.

## Reading the plan

| File outcome | Interpretation |
| --- | --- |
| UNCHANGED | Latest accepted source stamp and verified Linux identity still agree |
| METADATA_ONLY | Source metadata changed but the independent Windows digest still matches |
| NEW / MODIFIED | Proposed download, retaining displaced content on replacement |
| MOVED | Confirmed one-to-one local rename, including case changes |
| REUSED | Proposed independent local copy from a surviving verified file |
| DELETED | Unmatched former source path proposed for retention in history |
| LOCAL_CHANGED / MISSING_LOCAL / UNKNOWN | Unexpected destination state blocks the pair |
| UNSTABLE / UNRESOLVED | Incomplete source evidence blocks removal decisions |

The planner snapshots both sides again after comparisons. It rejects empty
or inconsistent inventories, ambiguous normalized names, symlinks, hard-linked
files, unknown schemas, incomplete generations and unmatched device bindings.
SFTP-only previews compare size and modification time. They conservatively
budget a transfer for changed files, without downloading contents to plan.
Metadata reuse cannot discover all silent corruption or replace a scrub.

The planner indexes old-only paths by size and accepted SHA-256. Match
confirmed Windows file IDs first, then prefer matching directory and filename
suffixes among equivalent duplicates. Lexical ties give reproducible reuse,
without proving original identity. Each old path can supply one rename.
A fresh local digest must also match. Closed ID permutations are annotated
for staging. Directory groups require matching file and directory suffixes,
including empty descendants. Partial moves remain individual operations.
Empty directories alone have no file action. Groups and cycles never add
extra bytes to file totals. Ordinary duplicates can reuse a surviving file
when pipeline.reuse_local_content is enabled. No writable hard links are planned.

## Estimates and limits

The deletion budget is the percentage of current catalog files rounded down,
bounded by the configured minimum and maximum, after excluding moves from
the removal count. A blocked preview provides no approval. The active hold
is checked independently. A partial selection omits other pairs and cannot
establish whole-job safety.

Network payload counts NEW and MODIFIED file sizes. Local reuse counts MOVED
and REUSED. History growth counts displaced versions and unmatched deletions.
Peak additional file data counts incoming files plus independent duplicate
copies. Existing retained bytes are already allocated. The preview combines
these estimates across selected pairs on each filesystem and checks the free
space floor. Estimates exclude filesystem allocation rounding, directory and
catalog overhead, transient transport overhead and competing writers. They
reserve no space. Replicated pairs show a blocked primary-only estimate
until Phase 6.

The [separate writer](publication.md) implements staging, durable publication
and restart recovery. Pipeline pacing and integration are pending. The preview
is neither an execution token nor a point-in-time snapshot. Writers revalidate evidence
under locks. Run `./scripts/run-tests.sh -k Engine` for isolated planner tests.
