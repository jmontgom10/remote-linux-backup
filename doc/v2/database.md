# Phase 3 · SQLite catalogs

[Schema](database-schema.md) · [Recovery](database-recovery.md) · [Roadmap](README.md)

Format 3 is a standalone library for Linux with Python 3.11 and SQLite 3.37
or later (STRICT tables). No installation, timer, backup command or dashboard
imports it. The safety hold and v1 receipts remain authoritative for the
installed engine. Do not enroll production directories or remove checkpoints.

## Ownership and scope

Each pair directory owns a private `.backup/integrity.sqlite3`. Only the
service account should access it. Exclude private state from Samba and
ordinary restore selections. A replacement host can read a single surviving
catalog without contacting Windows, the other disk or a coordinator.

Before calling the library, the future worker must hold the writer and
device locks, check the hold and Phase 2 mount plan, bind the exact pair
directory and verify source and storage identities. The library records
evidence supplied by that trusted worker. It cannot verify physical storage,
hash files or attest to the honesty of the caller. A manifest detects
inconsistency, not malicious rewriting of both catalogs.

## Walkthrough using temporary storage

From the Linux checkout this example exercises one primary-only publication.
The hashes and local file identity stand in for future worker measurements.

```bash
PYTHONPATH=scripts python3 - <<'PY'
from tempfile import TemporaryDirectory
from hashlib import sha256
from catalog import Binding, create, connect, uid, now, generations, records

with TemporaryDirectory() as root:
    binding = Binding(uid(), 'demo', 'primary', 'desk', 'user',
                      'D:/demo', 'example', 'sample-uuid', root)
    create(binding)
    with connect(binding) as db:
        g, v, p = uid(), uid(), uid()
        digest = sha256(b'abc').digest()
        generations.begin(db, g, 'baseline', sha256(b'config').digest(),
                          sha256(b'inventory').digest(), False)
        with generations.publish(db, g):
            records.accept(db, g, v, 3, digest, 'SOURCE_POWERSHELL', now())
            records.place(db, g, p, v, 'photos/example.txt')
            records.observe(db, p, 'baseline', digest, (8, 1, 3, 44, 55))
        print(dict(generations.head(db)))
PY
```

## Worker contract

1. Enroll only a new, empty, existing pair folder. Generate shared pair,
   generation, version, operation and path IDs once. Give each disk its own
   binding and catalog ID. Use identical acceptance and archive times.
2. Commit `generations.begin` on each required copy. Record `operations.intent`
   before changing files. Store source metadata, candidate ID, digest and
   relative staging path. Store no credentials. Confirm each durable local
   boundary with `operations.advance`. The phase names are local to each disk.
3. Future workers will perform file IO outside SQL transactions. Verify source
   stability, independent destination reads and complete inventories. Record
   failures in a separate durable transaction. A raised exception inside
   publication rolls back **all** its SQL, including any incident inserts.
4. For small standalone catalog examples, apply mappings in `generations.publish`.
   The [serial writer](publication.md) commits each completed operation and
   its file records in a short transaction, then uses `generations.publish`
   to advance the head only after final reconciliation.
   A move retains its path ID and version. A replacement archives the old
   mapping and creates new IDs. Supply fresh local evidence after each
   placement. Do not infer deletions from a partial listing.
5. Call `generations.acknowledge(primary, replica)` under the same writer lock.
   Only report redundancy if `compare` returns true and the physical plan
   remains valid. A primary-only job needs its local commit and clear status.
6. Use `transaction(db)` for related observations, incident changes and scrub
   checkpoints outside publication. Reads use `connect(binding, readonly=True)`.
   Keep dashboard requests on the future status snapshot.

## Verification

Run `./scripts/run-tests.sh` for all regressions or append `-k CatalogTests`
for the isolated catalog tests. The benchmark creates 30,000 synthetic
paths, versions and matches with a repeated digest. Its times measure SQL,
manifest computation and coverage iteration, excluding disk content reads.
The process interruption test kills only its own disposable child worker.

## Later phases

Phase 4 supplies [real source evidence](integrity.md). Phase 5 integrates journal replay,
moves and incremental publication. Phase 6 coordinates replicas. Phase 7
adds approved expiry and version retirement. Phases 8–10 add scrub scheduling,
recovery actions and status reporting. Phase 11 covers release preparation and cleanup. Phase 12 tests real restores.
