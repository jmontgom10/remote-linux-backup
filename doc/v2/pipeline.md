# Stages 5E.1 and 5E.2 · Scheduling and bounded publication

The [primary writer](publication.md) now schedules a single enrolled pair.
Use the [schema reference](configuration.md#pipeline) and [sample](backup.example.toml)
to review settings. The checkout does not activate the writer, alter a
safety hold or change the installed dashboard. Service integration is Stage 5F.

## Work order and recovery

1. Validate the mount, hold, lock, source and catalog. Planning still obtains
   any hashes required to classify moves and local duplicates up front.
2. Journal the generation and all intents. A new or changed copy can start
   pending without a digest. A source worker obtains references in batches
   of up to 100 names, 256 MiB and 64 KiB encoded input. One large file may
   exceed the byte target. The Windows helper enforces its own 1–4 worker
   limit. The coordinator checks every stamp and commits the whole batch
   before dispatching any of its transfers.
3. Reserve a file slot and its entire expected size before dispatch. Use
   the larger of the file and byte occupancy fractions to report pressure
   at 50%, 75% and 100%. At high pressure prioritize draining. The first file
   may exceed the byte budget only in an empty queue. Disk headroom still
   applies. Keep the reservation through transfer, independent local SHA-256,
   publication, archival and the per-file SQLite commit.
4. The coordinator processes verified results first. Workers own private
   files and return evidence. Only the coordinator changes current, history
   and SQLite. A local duplicate gets a separate inode. Metadata refreshes
   and move groups remain serialized. Source metadata and the staged identity
   are checked again before publication.
5. On failure signal cancellation, join workers and preserve the journal.
   On an explicit restart reconstruct reservations from copying, verified
   and published intents. Reconcile exchanges first, recheck closed candidates
   and restart disposable partials from zero. Completed targets need fresh
   identity checks. Only final reconciliation permits committing the generation.

The transfer adapter must be safe for the selected worker count and enforce
deadlines for blocked input. The Windows SSH client observes cancellation
while waiting for replies and during retry delays. An injected blocking
transport or SFTP runner must implement its own interruption mechanism.
The guard cannot forcibly stop arbitrary Python callbacks.

## Device and temperature policy

Auto follows the physical major/minor numbers from mount preflight and reads
each kernel queue's rotational flag. Only all-zero flags permit overlap.
Unknown, mixed and rotating media use short grouped writes followed by
reads. Explicit sequential or concurrent policy overrides that choice.
Neither override bypasses hardware checks. One worker of each type is the
default. The scheduler limits outstanding futures to available workers.

| Default CPU temperature | Write MiB/s | Local hash duty | Scheduling |
| --- | ---: | ---: | --- |
| Below 60 °C | 8 | 100% | Normal |
| 60 to below 64 | 6 | 80% | Normal |
| 64 to below 67 | 5 | 65% | Initial band |
| 67 to below 69 | 4 | 50% | Reduced |
| 69 to below 71 | 3 | 35% | Single intensive lane |
| 71 to below 73 | 2 | 20% | Drain, no fresh transfers |
| 73 to below 75 | 0 | 0% | Pause local blocks |
| 75 and above | 0 | 0% | Hard failure |

The first three edges are target minus seven, target minus three and
target. Heating reduces the budget immediately. Ordinary recovery requires
60 seconds at least two degrees below the current band's lower edge per
step. After cooldown, resume conservatively after 60 continuous seconds at
or below 70 °C. A warmer sample resets the streak. A 15-minute timeout,
active power fault, hold or mount change stops the job. The independent
guard samples every three seconds. Non-Pi jobs skip Pi sensors.

All workers share one write clock and one local read/hash duty clock.
When both lanes compete at normal temperatures each gets half of its
ceiling. Limits apply at bounded 256 KiB blocks, so an instantaneous sample
can differ from the sustained limit. Duty measures working time including
reads. Remote source hashing runs separately. The application controls
writes to its own staging files, not the kernel's eventual USB flush rate.

## Understanding progress

Pass a quick `report(snapshot)` callback to `Job` for structured status at
start, periodically during dispatch (30 seconds) and after the last file.
The report includes active worker counts, reserved files and bytes, waiting
candidates, pressure, temperature, mode and budgets. A file reaching 100%
transfer can still fail verification or publication.

* Overall percent uses verified, published and committed target bytes over
  planned changed bytes. Unchanged paths are outside this generation.
  Zero-byte-only plans use file completion. Generation success still requires
  the final reconciliation. Resumed and locally reused bytes are identified
  separately. Published bytes per second excludes previous runs.
* ETA uses a separate rolling two-minute estimate. Each byte earns one third
  of its estimated work for source hashing, one third for transfer and one
  third for local verification. Absolute positions from concurrent files
  count once. A commit replaces that file's estimate with its full size.
  For example, a fully hashed 900 MiB file halfway through transfer has
  450 MiB of estimated work and zero published bytes.
* Equal weights are an initial approximation. Metadata, archive checks,
  transport stalls, local moves and heat can change the estimate. Providers
  without intermediate hash reports get hash credit at batch completion.
  A recovered source digest or closed candidate reduces remaining work
  without contributing to this run's rate. With no measured work rate ETA is unknown. Only completed work earns zero
  seconds remaining.

## Isolated regression checks

Run `./scripts/run-tests.sh -k Pipeline`, then `./scripts/run-tests.sh`.
Tests use temporary pairs, synthetic temperatures and simulated sources.
Stage 5E.3 hardware measurements require separate authorization.
