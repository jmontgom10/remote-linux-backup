# Stage 5E.3.1 · Benchmark tools

The preview tools do not authorize a hardware run. Stage 5E.3.2 adds a
single foreground experiment with explicit `--run B01`, `--authorize-isolated-b01`,
`--manifest-sha256` and `--stop-epoch` (UTC seconds, at most two hours ahead).
Use a supervisor with an independent process-group timeout before any outage.
Ctrl-C interrupts the foreground job. There is no background stop service.
Neither timers nor the production hold are changed. Production always rejects
a hold. B01 alone requires the unchanged historical 75.21 °C trip, the exact
test paths, an unused benchmark directory, the Toshiba UUID and at least
100 GiB reserve. A changed hold or new fault terminates the trial.

The launcher derives an in-memory primary-only plan from the private
`~/photos-plan.toml` connection and disk identity. The source must first pass
Windows validation. Supply the SHA-256 of the sibling manifest. The launcher
checks the complete inventory and compares the final catalog against it.
Compile BenchmarkReader.cs alongside BackupHash.cs using the .NET Framework
C# compiler, System.Web.Extensions.dll and /main:BenchmarkReader to produce
BenchmarkReaderV2.exe beside the original Windows helper. One pinned SSH
master carries separate read-only commands. Each file transfer uses a fresh
reader with a single request and explicit end marker. Every metadata check
reopens its file. Metadata and hashes use the independent BackupHash.exe worker.
Keep this transport constant when comparing future results.

## Safe previews

On Windows, Python 3.11 or newer must be available as `python.exe`.
The default PowerShell action is the same as this explicit preview.

```powershell
.\scripts\benchmark-data.ps1 -Describe
```

From the checkout on the Linux server, use these read-only commands.

```bash
./scripts/backup-benchmark --list
./scripts/backup-benchmark --dry-run B01
./scripts/backup-benchmark --dry-run B02
./scripts/backup-benchmark --dry-run B11 --base B04,B07,B08
./scripts/backup-benchmark --preflight B01
./scripts/backup-benchmark --status
```

Preflight reports local blockers and intentionally returns exit code 2. It
checks for the hold, mount, redirected paths, an occupied destination and
minimum payload space. It cannot validate Windows, a private configuration,
the final disk reserve, the actual device UUID or kernel journal access.
The full storage and safety checks are still required before any future run.

## Workload for a later authorized session

| Directory | Files | Bytes per file | Total MiB |
| --- | ---: | ---: | ---: |
| small | 1,024 | 65,536 | 64 |
| medium | 64 | 4,194,304 | 256 |
| large | 4 | 134,217,728 | 512 |
| oversized | 1 | 1,073,741,824 | 1,024 |
| **Total** | **1,093** | | **1,856** |

After approval, the PowerShell switch `-Create` writes the complete workload
under `D:\test-backup-data\benchmark`. The existing parent must be a direct
directory. Each file uses a deterministic SHAKE-256 stream keyed by version,
relative name and block offset. Contents are written in full. The adjacent
`D:\test-backup-data\benchmark.manifest.json` holds sizes and SHA-256 digests
outside the source tree. The `-Validate` switch independently regenerates the
expected bytes, checks the file list and compares the manifest. Both operations
can take time. Neither is part of the automated suite. Creation refuses an
existing folder or manifest. Inspect partial results manually after a failure.

Reserve a fresh target for each run below
`/mnt/storage-hdd01/backups/MONTGOMERY-DESK/test-backup-data/benchmark`.
Previews show the per-profile path. Repetitions require distinct fresh roots.
Never repurpose a populated pair, production catalog or photos fixture.

## Experiment matrix

| Profile | Change from baseline |
| --- | --- |
| B01 | Sequential I/O and one staging slot |
| B02 | Auto I/O, four slots, 512 MiB, one worker per stage, 8 MiB/s ceiling |
| B03 | Concurrent I/O |
| B04 | Concurrent I/O and two transfers |
| B05 | B04 with two verification workers |
| B06, B07 | Previous winner with two or four source hash workers |
| B08, B09 | Previous winner with two slots and 128 MiB or eight slots and 1,024 MiB |
| B10, B11 | Previous winner with a 4 or 6 MiB/s ceiling |

B01 and B03–B05 inherit other settings from B02. Later plans require a
`--base` chain starting with B01–B05, followed by any later winners in
experiment order. Omit a group if the incumbent won. Keep thermal protection
enabled. B01 still permits source hash lookahead. Its single slot serializes
transfer through commit. Compare B01 and B02 first. Only investigate other
groups if the results justify them. Alternate the best two candidates for
three runs each. Prefer the cooler, simpler configuration within 5% of the
best acceptable published throughput.

## Measurements and interpretation

The opt-in `benchtools.recording.Recorder.capture` context observes an existing
[primary job](pipeline.md). It accepts the validated manifest's files mapping,
a system sampler, profile and prior winners. It checks declared worker and
queue settings against the job. An independent source hash or size disagreement
stops processing before admission. Only fresh full-copy runs are comparable.
A caller must supply an isolated job, trusted results root and host metadata.
Only the dedicated B01 launcher connects this observer to a hardware job.

The guard supplies three-second readings. LinuxSamples uses procfs and sysfs
for CPU utilization, frequency, I/O wait, load, memory, swap, aggregate
non-loopback networking and physical disk counters. Disk and network rates
use bytes per second, swap rates use pages per second. Other host traffic can
affect these measurements. SMART data comes from the existing dated cache
approximately once per minute. A supplied kernel watcher must count relevant
USB, power and filesystem faults. Missing fault coverage is inconclusive.
The coordinator separately emits pipeline observations approximately every
three seconds when available. A blocking metadata query can delay those samples.

The intended report location is `~/benchmark-results/<UTC timestamp>-Bxx/`.
Read the latest completed report with `./scripts/backup-benchmark --report`
or supply the exact run directory name. A failed run can also have a report.

| Artifact | Interpretation |
| --- | --- |
| environment.json | Allowlisted host, storage and software version fields |
| configuration.toml | Resolved benchmark knobs only, no remote credentials |
| system.csv | Guard samples, CPU and storage counters, health and SMART age |
| pipeline.csv | Worker counts, backlog, partial bytes, limits, ETA and signed error in seconds |
| files.csv | Monotonic seconds from start to each measured boundary and wait durations |
| summary.json | Verified throughput, concurrency, staging waits, thermal statistics and ETA error |
| report.md | Human-readable outcome, throughput and file group percentiles |

Source timestamps measure the provider batch request and return. They include
SSH overhead and cannot separate individual Windows worker CPU times. Active
stage throughput divides bytes by the union of busy intervals. Effective
workers divide summed worker time by that union. Overall throughput divides
committed bytes by total elapsed time including final reconciliation.
Admission wait measures time when a ready head is blocked by the staging
window or drain policy. The post-publication interval includes remaining
durability and metadata checks as well as SQLite. ETA error compares each
positive estimate with actual time remaining on successful runs. Measurements
are buffered until exit. An abrupt power loss may leave only the run metadata.

## Thermal review

Measure the median idle temperature for one minute before opening the Windows
connection. Require a further three continuous minutes within 2 °C. A sample
gap over six seconds breaks that streak. Use the maximum time-weighted
five-minute rolling mean as sustained temperature. Runs under five minutes or
with incomplete temperature coverage cannot earn a passing thermal grade.

| Grade | Sustained °C | Peak °C | Additional conditions |
| --- | ---: | ---: | --- |
| Excellent | ≤65 | <69 | No cooldown or repeated drain |
| Acceptable | ≤68 | <73 | No cooldown or repeated drain |
| Marginal | Higher or unstable | <75 | Review cooldowns, repeated drains or resource contention |
| Failed | Any | ≥75 or guard failure | Also any integrity, kernel or job failure |

The summary's band indices 0–6 follow the [default thermal bands](pipeline.md).
Review frequency oscillation, swap and impact on other services separately.
Thermal grading cannot establish safety by itself.

## Verification and next gate

Run `./scripts/run-tests.sh -k Benchmark` or the full `./scripts/run-tests.sh`.
The suite creates only tiny temporary fixtures. Leave the production hold in
place. Each hardware trial requires separate review and a fresh target.
