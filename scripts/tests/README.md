# Backup test suite

`test_benchmark.py` covers [benchmark preparation](../../doc/v2/benchmark.md),
profile inheritance, command restrictions, synthetic thermal and rate calculations,
manifest checks, rollback and reports. Run `./scripts/run-tests.sh -k Benchmark`.
Only tiny disposable fixtures are used.

`test_pipeline.py` exercises [thermal scheduling and bounded workers](../../doc/v2/pipeline.md)
with synthetic sensor readings, temporary catalogs, concurrent transfers,
forced interruption, partial ETA and committed progress. Run
`./scripts/run-tests.sh -k Pipeline` for focused checks. No hardware benchmark runs.

`test_publication.py` exercises [primary publication and recovery](../../doc/v2/publication.md)
on real temporary files. It kills only disposable child workers at named
boundaries, tests interrupted swaps and archive-first recovery, and checks
that holds, collisions, stale evidence and insufficient space block writes.

`test_engine.py` covers [planning](../../doc/v2/planning.md), including real
read-only catalog snapshots, unstable sources, duplicate matches, swap cycles,
directory grouping, hold visibility and shared-device capacity.

`test_integrity_workers.py` and `test_integrity_pipeline.py` cover Phase 4
protocols, stability, local rclone, thermal controller selection and catalog
publication. See [integration checks](../../doc/v2/integrity.md) for Windows tests.

`test_catalog.py` tests [catalog format 3](../../doc/v2/database.md) in
temporary pair directories, including forced interruption of a child process,
snapshot validation, peer comparison and 30,000 synthetic file records.

`test_storage_plan.py` covers schema 2, isolated multi-root initialization,
and synthetic Linux mount, capacity and disk topology failures.
It needs no physical test disks.

From the checkout on Linux run:

    ./scripts/run-tests.sh

Run one group or case with a substring filter:

    ./scripts/run-tests.sh -k MoveSafety
    ./scripts/run-tests.sh -k source_empties

Use Python 3.11+, bash, rclone, util-linux and systemd-analyze. The runner
copies scripts and unit templates into a temporary directory and generates
a configuration from backup.example.toml. Do not point these tests at a real
configuration. Use the runner rather than directly invoking discovery.

| File | What a failure may indicate |
| --- | --- |
| test_policy.py | Invalid pair selection, stale verification, unsafe deletion, retention or hardware fault handling |
| test_protection.py | Deletion budgets, protected paths, stale approvals, archive recovery, checksum races and worker exit codes |
| test_regression.py | Wrong restored contents, partial moves, wrong hashes, or unsafe move handling |
| test_commands.py | Incorrect worker or timer selection, missing readiness checks, or unexpected privileged actions |
| test_dashboard.py | Terminal geometry, stale readings, device identity, cache and event retention, rclone telemetry and CLI snapshots |
| test_smart.py | Device enrollment, SAT and Samsung USB drivers, nonzero SMART status, cache freshness, drive replacement, temperature and error warnings |
| test_initialization.py | Unverified pairs skipped, verified pairs recopied, source identity changes, or unsafe recovery after a failed copy or verification |
| test_checkpoints.py | Interrupted comparisons, filtered retries, stale or incomplete matches, Windows change stamps, unsafe files and resumed ETA |
| test_windows_batches.py | 29,938 synthetic paths, encoded size bounds, isolated retries, deadlines, child cleanup, stalled counters and dashboard phases |
| test_version.py | Automatic revision increments, exported source and shallow clone reporting |
| test_recovery.py | Scheduled initialization, verification gates, source binding, bounded connection retries, cancellation and safety holds |
| test_integrity.py | Calendar independence, legacy defaults, deferred hashing and read-only mismatch reporting |
| test_reconcile.py | Late source changes, restricted deletion lists and hash-based replacements |
| test_adaptive.py | Cooldown, rising thresholds, live rate control and SHA-256 validation |
| test_backup.py | Mount and source checks, corruption, locks, restoration and retention |
| test_moves.py | Nested folder moves, duplicate content, same-size edits and unsafe paths |
| test_schedule.py | Calendar examples, defaults, invalid input and customized timer detection |

The live adaptive test uses an 88 MiB temporary local copy with simulated
temperature readings. It needs loopback port 15572 free and takes about
30 seconds. Run the suite outside active transfers.

The tests use synthetic inventories for boundary conditions, real local
rclone for content comparisons, and stubs for service control. Discovery runs each test method directly. Some deliberately exercise error paths.
Only the final unittest summary determines success. An assertion failure
records the expected behavior and observed difference. An error needs
investigation of the test environment or an unexpected exception.
Individual subtests are grouped under their parent test method.

No backup service is started. No Windows key, connected disk, live timer or Pi
sensor is needed. This suite cannot establish actual network reliability,
power stability, sustained performance, boot scheduling or restore readiness
for a production dataset.
