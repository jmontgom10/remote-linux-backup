# Stages 5C and 5D · Staging, publication and restart

[Read-only planning](planning.md) · [Catalog](database.md) · [Recovery policy](database-recovery.md)

The [bounded pipeline](pipeline.md) drives this Python library for a single enrolled primary pair. No shell
command invokes the new writer. `backup-plan` is still read-only. Do not
start production services to test this library. The installed engine, service
hold, user configuration and development mirror are independent of these tests.

## Run the isolated checks

From the Linux checkout:

    ./scripts/run-tests.sh -k Publication

Run `./scripts/run-tests.sh` for the full suite. The focused tests create
their own small SQLite catalogs and files below temporary directories. Only
the temporary fixture uses a simulated source, mount discovery and hold
path. The tests use real Linux rename operations, directory locks and SQLite
transactions. The interruption tests send SIGKILL only to a disposable child.
They exercise process death, not drive firmware, actual power loss or USB
disconnection. The fallback test forces exchange to report unsupported.

## Writer contract

`engine.recovery.Job(config, spec, binding, scan, provider, transfer).run()`
returns a committed generation ID or None when the catalog already agrees.
Inputs come from a trusted coordinator. Never pass an operator preview as
a write authorization.

* `config` is a validated storage plan, `spec` its enabled primary-only pair,
  and `binding` the enrolled catalog identity. The pair root and SQLite
  catalog must already exist on validated storage.
* `scan()` returns a complete mapping of relative names to Phase 4 stamps
  and a set of directories. Directory structure for files is created on
  demand. Empty-only directory publication is outside this file engine.
* `provider.query(sizes, hashing=True)` obtains independent source references.
  Metadata queries revalidate individual sources. The provider, listing
  and transfer must address the same trusted source.
* `transfer(name, stream)` writes bounded blocks to the supplied binary sink.
  The coordinator owns flush, fsync and close. A production adapter must
  supervise transport deadlines, kernel faults and service cancellation.
  It must not open a destination path itself.
* A development-only event callback identifies interruption boundaries.
  No callback is needed for normal use.

The job checks the real safety hold before locking, during writes and before
publication. It never removes the hold. Locks cover the first active storage
root and then the pair directory. The job compares binding, mount instance,
device and root inode, enforces space checks, and shares one adaptive budget across
all local hashes and writes in Pi mode. The directory locks coordinate these library
writers. Keep other writers, services and Samba clients out of the private
tree. Full service integration remains Stage 5F.

## Filesystem layout

    current/album/a.jpg
    history/<UTC timestamp>-<generation UUID>/album/a.jpg
    .backup/staging/<operation UUID>/part
    .backup/staging/<operation UUID>/candidate
    .backup/integrity.sqlite3

Each operation uses a private slot on the destination filesystem. Only
`part` is disposable on retry. An oversized stream is stopped before the
excess bytes are written. The worker flushes a complete file, syncs it and
renames it to candidate without overwriting an existing path. After source
revalidation it independently reads the candidate and compares SHA-256.
A mismatch leaves the file for investigation and blocks publication.

New files use Linux renameat2 with RENAME_NOREPLACE. For replacement, first
prove the previous local identity and checksum. RENAME_EXCHANGE swaps the
verified candidate and current name. The previous content now in staging
moves to its unique history name. An unsupported exchange falls back to
archiving the previous file first, then publishing the new one. This fallback
can leave the current name temporarily absent. The verified predecessor
remains in history. If no-clobber rename is unavailable the job must stop.
Sync affected directories before advancing the journal.

Local duplicates receive independent files. Metadata refresh preserves
the version ID. Renames preserve the inode and use no-clobber publication.
Swaps park originals in separate slots before restoring final names. The
corresponding path keys change together in one SQLite transaction. A whole
directory annotation is executed as verified file operations for now.

## Restart protocol

A single short transaction records the pending generation and its intents.
The five journal phases are complemented by evidence on disk. They do not
need a separate SQL state for every individual system call.

| Durable state | Evidence and action on restart |
| --- | --- |
| pending | Confirm the unmodified original or absent new target before transfer |
| copying | Restart only a private partial from byte zero. Verify an existing complete candidate without another download |
| verified | Determine whether exchange, archive-first or publication already happened. Require the original inode and expected digests where applicable |
| published | Verify current and locate the predecessor in exactly one of staging or history. Finish archival once |
| complete | Recheck accepted source and local stamps, including new history. Skip that transfer |
| Pending generation with completed operations | Reconcile the complete inventory, remove only empty operation slots and commit the head |

Each completed file or swap group has a short transaction for mappings,
observations, retention dates and journal completion. No transaction spans
a file transfer or a filesystem hash. While work is pending the head pointer
still identifies the last finished generation, but some path records already
reflect completed changes. Readers must reject pending catalogs as incomplete.

A caller must explicitly invoke the job again after an interruption. The
same configuration and source inventory are required. A changed source,
changed policy, unresolved incident, altered completed file, missing
predecessor, unexpected link or ambiguous layout stops recovery. Preserve
the catalog, journal, private slots, current files and history for review.
Never delete the pending generation, edit acknowledgement flags or force a
new baseline to bypass a failed check. A hold blocks retries as well.

## Scope boundaries

The library does not run automatic retries, arm timers or replace the
existing backup commands. Stage 5F
connects the transport and service lifecycle. Redundant publication belongs
to Phase 6. Plans containing unmatched source deletions are refused until
Phase 7. Replacement history is retained now, without expiry or pruning.
