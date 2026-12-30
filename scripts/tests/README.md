# Backup test suite

From the checkout on Linux run:

    bash scripts/run-tests.sh

Run one group or case with a substring filter:

    bash scripts/run-tests.sh -k MoveSafety
    bash scripts/run-tests.sh -k source_empties

Use Python 3.11+, bash, rclone, util-linux and systemd-analyze. The runner
copies scripts and unit templates into a temporary directory and generates
a configuration from backup.example.toml. Do not point these tests at a real
configuration. Use the runner rather than directly invoking discovery.

| File | What a failure may indicate |
| --- | --- |
| test_policy.py | Invalid pair selection, stale verification, unsafe deletion, retention or hardware fault handling |
| test_regression.py | Wrong restored contents, partial moves, wrong hashes, or a regression in one of the four original scenarios |
| test_commands.py | Incorrect worker or timer selection, missing readiness checks, or unexpected privileged actions |
| test_integrity.py | Calendar independence, legacy defaults, deferred hashing and read-only mismatch reporting |
| test_reconcile.py | Late source changes, restricted deletion lists and hash-based replacements |

The tests use synthetic inventories for boundary conditions, real local
rclone for content comparisons, and stubs for service control. The original
scenarios run as subprocesses. Some deliberately exercise error paths.
Only the final unittest summary determines success. An assertion failure
records the expected behavior and observed difference. An error needs
investigation of the test environment or an unexpected exception.
Individual subtests are grouped under their parent test method.

No service is started. No Windows key, connected disk, live timer or Pi
sensor is needed. This suite cannot establish actual network reliability,
power stability, sustained performance, boot scheduling or restore readiness
for a production dataset.
