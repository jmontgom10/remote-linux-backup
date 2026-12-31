# How Remote Linux Backup works

[User's guide](users-guide.md) · [Project overview](../README.md)

Start with one question. **What happens when I type `start-backup`?**
The command selects a systemd job, the job starts a supervisor, and the
supervisor launches a worker. The worker decides what should happen to
each folder. Only rclone transfers file contents.

## Dashboard observations

The installed `backup-status` entry point runs `dashboard.py`. Its renderer
accepts the same snapshot exported as JSON. `monitor.py` samples Linux
counters, device UUIDs, Pi sensors and systemd independently of the workers.
CPU and RAM refresh every two seconds, units every ten, mounts every thirty
and the optional SMART cache every ten seconds. No viewer opens a remote session
or polls the authenticated rclone control endpoint.

The installer runs `status_index.py` with read-only mirror access to count
local files. Guarded workers use `telemetry.py` to publish atomic private
snapshots in `/run/linux-backup/live.json` and bounded history in
`/var/lib/linux-backup/status.json`. These directories use systemd mode 0700.
The run lock serializes pair writers. A separate reader drains rclone JSON
progress every two seconds and forwards errors to the guard. The thermal
control interval is unchanged. Mirror inventories supply logical sizes and
archive sizes refresh after generation changes. No credentials are recorded.
Status files include paths and are retained on uninstall. Jobs can continue
if writing the status snapshot fails.

For baseline verification, the worker saves the source inventory byte total
and start time before launching the comparison. The dashboard halves the
aggregate rclone `check --download` byte counter because it measures reads
on both sides. Per-file bytes from `transferring` already describe one side.
The queue total and ETA from rclone can cover only the files discovered so far
and are ignored for verification. The display bounds progress at the inventory
size. Retries or changes during comparison can distort this estimate.

For independent audits, the mirror pass starts its own clock after source
hashing. The SHA-256 reader reports block lengths without rereading files.
Snapshots include the current filename, offset and aggregate bytes at most
every two seconds during hashing. The total covers shared paths on the mirror.
Both estimates divide remaining bytes by the average rate for the pass,
including cooling pauses. ETA stays blank during the first ten seconds,
without usable progress, on reported errors and at the end of the byte pass.
Resumed bytes count toward completion but are excluded from the rate used
for ETA. Only the normal verification checks can authorize a baseline.

### Windows inventory and checksum requests

`moves.batches` limits each request to 250 paths and 64 KiB on the wire,
including JSON escaping, Base64 padding and a newline. PowerShell reads
one line so it can start before the SSH input stream closes. Only fixed code
appears in the command. Each complete reply must have one indexed record
per path in order. Only validated batches enter the in-memory result.

The Windows worker starts a .NET timer before reading input. The timer
exits that worker with code 124 after 90 seconds for metadata or 3,600
seconds for hashing. The Linux caller uses a slightly longer subprocess
deadline to kill and reap a stuck SSH client. The remote timer remains
independent if the local worker is stopped. It cannot clean up old sessions
started by earlier releases. Both PowerShell paths require `Add-Type`.

Inventory progress is independent of comparison counters. The status file
tracks the last change in work separately from its last refresh. Sensor
heartbeats and retries of the same batch leave that timestamp unchanged.
The supervisor warns once per stalled interval while hardware checks continue.

### Baseline checkpoints

The [Phase 2 storage resolver](v2/phase-2.md) maps each destination to
its own root and filesystem UUID. The [Version 2 design](v2/architecture.md)
defines a future migration from these temporary receipts to durable records.

[checkpoints.py](../scripts/checkpoints.py) runs under the existing locks.
The worker fingerprints each path using the comparison format version, pair
identity, storage UUID, destination, both inventories and local device, inode,
size, mtime and ctime. PowerShell-enabled Windows sources also supply creation,
write and change times and length through a numbered metadata query over SSH.
SFTP-only sources expose size and mtime. The SHA-256 fingerprint identifies
metadata and is not a content digest or a defense against a malicious writer.

At each attempt the worker atomically compacts the private `.verify-progress`
file to matching records. A pipe reader consumes complete `--match -` lines
from rclone, appending one fingerprint for each expected match. The writer
syncs on receipt after ten seconds and when the pipe closes. Torn records
cannot match. No dashboard statistic grants credit. If all records survived a
failed run, the smallest file is checked again to require a clean child exit.

When reusing files, `--files-from-raw` restricts the full byte comparison to
the remaining paths. Both trees must agree on names and sizes before filtering.
The job requires a complete report, a successful child exit and fresh matching
inventories and fingerprints before deleting the checkpoint and publishing
`.verified`. An interruption between those last steps can require a fresh pass.
Neither a partial checkpoint nor a failed comparison opens the sync gate.

### SMART collection boundary

`backup-smart.timer` runs a separate oneshot every ten minutes. Installation
exports only mountpoints and filesystem UUIDs to a root-owned allowlist.
The isolated Python interpreter runs a root-owned copy of `smart_collector.py`
under `/usr/local/lib/linux-backup-smart`. It never imports the checkout.
The unit confines filesystem writes to its state directory and private temp
space. No sudoers or raw disk group changes are required.

At each poll, lsblk resolves direct partitions to whole disks. The nearest
USB ID selects SAT for the Toshiba 0480:a301 and sntasmedia for Samsung
04e8:4001 or 04e8:61fb. Other supported disks use smartctl detection.
The fixed command requests JSON health and attributes with standby protection.
Nonzero health bits remain meaningful. The cache tracks counters across
successful samples of the same drive using a UUID, model and serial digest.
Atomic replacement publishes `/var/lib/linux-backup-smart/readings.json`
to the installing account's primary group. Standby and error polls keep
the previous sample dated. Stale data cannot report a current pass.

## Follow a job across files

```mermaid
flowchart TD
    B["start-backup"] --> C["baseline service"]
    V["start-backup --verify"] --> D["verify service"]
    S["start-sync"] --> I["Check all identities"]
    I -->|scheduled| T["persistent configurable timer"]
    I -->|unfinished scheduled baseline| M
    T --> M["sync service"]
    I -->|periodic mode| AT["backup-audit.timer"]
    AT --> AU["backup-audit.service"]
    AU --> G
    O["start-sync --once"] --> I
    I -->|all verified, once| M
    I -->|pending one-shot| G
    C --> G["guard.py"]
    D --> G
    M --> G
    G --> W["backup.py"]
    F["settings.py reads backup.toml"] -.-> G
    F -.-> W
    W -->|Pi transfer or verification| A["adaptive.py"]
    A --> R["rclone"]
    W -->|other operations| R
    R -->|SFTP reads| H["Windows source"]
    R -->|local reads and writes| L["Linux current and history"]
```

The arrows show control or access. File data travels from Windows to Linux.
No Windows backup agent or Samba share is required. Samba can expose files
separately if the administrator grants access. One checkout supports one
remote Windows host and multiple folder pairs.

| Begin here | Next file | Question answered |
| --- | --- | --- |
| [start-backup](../scripts/start-backup) | [baseline unit](../systemd/backup-baseline.service) or [verify unit](../systemd/backup-verify.service) | Which mode runs after the shell returns? |
| [start-sync](../scripts/start-sync) | [timer](../systemd/backup.timer) and [sync unit](../systemd/backup.service) | When can a mirror change or remove files? |
| [guard.py](../scripts/guard.py) → `guard()` | [backup.py](../scripts/backup.py) → `__main__` | Who stops a job and who owns its data? |
| [settings.py](../scripts/settings.py) | [configuration template](../backup.example.toml) | Where do host, mount and source values come from? |
| `backup.py` → `run()` → `rc()` | [adaptive.py](../scripts/adaptive.py) → `transfer()` | Which operations have a bandwidth limit? |
| [stop-backup](../scripts/stop-backup) and [stop-sync](../scripts/stop-sync) | systemd | Which jobs stop and which schedule survives? |

## Installation and process boundaries

[install.sh](../scripts/install.sh) runs as the backup account, resolves the
real checkout, checks dependencies and runs a Python preflight. That preflight
imports the same settings and validators as a job. It checks mounted devices,
sensors and local file readability. Only a remote listing or transfer proves
that Windows accepts the key.

The installer substitutes the checkout, user, mount and writable root into
unit templates in a temporary directory. It validates them with
`systemd-analyze verify`, installs them in `/etc/systemd/system` and creates
four links under `/usr/local/bin`. This explains why a script edit takes
effect on the next invocation but a template edit requires reinstallation.
The old activation hook is retired. Nothing schedules sync after verification.

The four services are systemd oneshots with no start timeout. They run as
the installing user in the checkout with journal access, a private temporary
directory, restrictive file permissions, read-only home and a write exception
for the storage root. `RequiresMountsFor` orders startup after the mount.
UUID validation separately detects the wrong disk. Network readiness does
not guarantee that the desktop is awake.

The guard is the main service process. Its children include a kernel journal
reader and the Python worker, which in turn starts rclone. On guard failure,
systemd stops remaining processes in the service control group. A manual
invocation of the Python worker bypasses that supervision. Use the commands
for live jobs.

## Inside backup.py

Read section 6, **Command entry point**, first. Then follow the numbered
helpers in the source.

1. **Build the plan.** `settings.py` loads the checkout's private TOML at
   import time. `pairs()` checks entry keys, ignores disabled paths, converts
   Windows drive syntax to SFTP syntax and rejects overlapping destinations.
   Relative pair destinations are joined to `storage.root` before the
   same containment and overlap checks used for absolute paths. A pair may
   own the entire root only via its absolute path with no other pair enabled.
2. **Decide whether synchronization is permitted.** `drive()` checks the exact
   primary mount. `ready()` requires an existing current directory and a
   regular verification marker containing the JSON identity of host, user
   and normalized source. Sync checks all pairs before processing the first
   and repeats the check inside each pair lock.
3. **Choose a transfer engine.** The worker sets the `desk` SFTP remote in
   environment variables. It supplies key and known-hosts paths, disables
   remote shell commands and uses `--config /dev/null`. `rc()` dispatches
   live Pi writes to the controller. Plain subprocesses handle inventory,
   verification, preview and non-Pi operations.
4. **Prune completed archive generations.** `expire()` runs only after a
   successful sync for that pair. See the retention rules below.
5. **Process one destination.** `run()` inventories relative file paths with
   recursive `lsjson --files-only`, rejects an empty source, prepares the
   directories and chooses the operation. The path sets use memory in
   proportion to the file count, regardless of total bytes.
6. **Serialize the plan.** The entry point takes an exclusive
   `.run-lock` across the pair loop. `run()` also locks each destination's
   `.lock`. Open descriptors own the locks. A leftover filename alone does
   not indicate a running job. The first error ends the run. Earlier pair
   changes remain, and later pairs may not have started.

### What each mode changes

The shell runs `plan-init` before scheduled activation or a one-shot sync.
Exit 10 identifies unfinished pairs. One-shot mode waits for a transient
`backup-initialize.service` and rechecks readiness. Persistent startup arms
the timers first and queues the existing sync service without waiting.
The guard checks the active timer to select scheduled mode. Under the run
lock each scheduled invocation checks every identity and initializes pending
pairs. A new `.initializing` record binds interrupted copies to their source.
Successful comparison atomically publishes `.verified` and removes the pending
record. The scheduled worker checks all markers before any mirror operation.

| Mode | Operation and effect |
| --- | --- |
| `list` | Check local mount and configuration, print enabled pairs and exit. |
| `ready` | Also check each verification marker. Neither mode checks Windows connectivity. |
| `plan-init` | Check every identity and list missing markers without transferring files. |
| `initialize` | Copy and fully verify only unverified pairs, without a deletion pass. |
| `scheduled` | Initialize pending pairs, then sync already established pairs. |
| `scheduled-audit` | Defer a read-only audit when any pair has an unfinished baseline. |
| `preview` | Acquire the run lock and simulate `copy --dry-run`. No data transfer, sync deletion plan or verification. |
| `copy` | Clear prior verification for the pair. Add or replace files, archive displaced versions and retain destination-only files. |
| `verify` | Clear prior verification and run `check --download` against both sides. Write a new marker only on success. It can create missing container directories but never repairs contents. |
| `audit` | Require verification, compare path sets and SHA-256 for common files, and retain existing markers. Differences fail the job after all pairs have been compared. |
| `sync` | Require verification. Archive changes, mirror removals after transfers, then expire eligible history. The marker persists across syncs. |

### A concrete file lifecycle

Suppose `D:\Test\notes\plan.txt` is mirrored under `/srv/backup/mirrors/notes`.
After copying version A, verifying, synchronizing version B and then deleting
the source during a later sync, the pair might look like this.

```text
mirrors/
  .run-lock
  notes/
    .lock
    .verified
    current/                            plan.txt is now absent
    history/
      20261229T100000.000000Z/plan.txt  version A, replaced by B
      20261229T103000.000000Z/plan.txt  version B, later deleted
```

This example assumes other source files remain. An empty source is refused.
Archive directories contain only displaced files. A timestamp identifies
the start of the operation for that pair. Each successful sync removes
recognized, non-symlink generations older than 30 days measured from the
later of the UTC name and directory modification time. Cleanup can occur
later if sync is disabled or failing.

### How deletion protection works

```text
missing = old-only paths minus content-verified moves
limit   = min(maximum, max(minimum, floor(current file count * percent / 100)))
```

With the default 5 percent, floor 1 and cap 100, for 30 files the limit is 1.
For 200 it is 10. For 10,000 it is
100. Exceeding the limit rejects the pair before sync. The worker also
passes `--max-delete` and `--delete-after` to rclone because the source
can change between inventory and transfer. Same-path replacements do not
count. Unmatched renames can still appear as additions and deletions. These checks
cannot make a changing source into an atomic snapshot. A failure can leave
partial progress.

The scheduled journal lists up to 20 protected paths. Review enumerates
every unmatched path and issues an over-budget token per pair. Its prefix
selects the enabled pair. The digest covers host and source identity, root,
volume UUID, policy, both size/time inventories, planned moves and the local
stat identity of each proposed removal. Approval recomputes the plan under
both locks before mutation. Only an exact match raises the rclone cap to the
reviewed count for this invocation. The ordinary filtered deletion list,
source rechecks, verification marker and history rules continue to apply.
The digest detects stale plans and conveys no authentication or expiry.

### Copy and deletion boundaries

[reconcile.py](../scripts/reconcile.py) checks the source inventory before
copying and again after a non-deleting copy. In every-sync mode it compares SHA-256 for files
of equal size, forces mismatches through a targeted copy with history and
leaves unchanged payloads in place. In SFTP-only mode the hash computation
streams bytes through rclone. With PowerShell available the remote digest
comes from Windows. This comparison can be disk-intensive on both hosts.

Only pre-approved unmatched paths are passed to the final filtered sync.
A new disappearance after the last check cannot expand this list. If no
deletions were planned, there is no deletion pass. A change during the run
may still need a later sync. Empty obsolete directories are removed locally.

### Local reuse before sync

[moves.py](../scripts/moves.py) groups removed and added paths by common
sizes. For those candidates only, one separate SSH session runs a fixed
PowerShell program on Windows with a list of paths on stdin. The Pi hashes
its local candidates. A queue for each size and SHA-256 digest pairs old
and new names one to one, including duplicate files. rclone itself still
uses SFTP with shell commands disabled. Both connections use the configured
identity and known hosts. An unreadable candidate or malformed reply aborts
the plan. Pi hashing uses the verification controller before the transfer loop.

After the unmatched deletion count passes, Linux renameat2 with
RENAME_NOREPLACE moves each file within current. The worker restores the
source modification time for rclone's comparison. A folder operation is a
series of atomic file renames, not a transaction. A retry inventories the
resulting tree. The reconciliation phase handles new and edited data and directory cleanup.

## Two independent monitoring loops

### The guard decides whether work may continue

[guard.py](../scripts/guard.py) follows new kernel messages and reads the
worker's combined output. A selector multiplexes the two pipes. Separate
buffers preserve incomplete lines between reads. The guard checks error
patterns, worker exit status and loss of the kernel stream.

About every three seconds it compares mounted UUIDs, mount IDs and device
numbers against the starting state. Pi mode also records USB parent device
numbers when available. Every configured extra mount must stay present.
The kernel filter is system-wide, so even an unrelated USB reset may stop
the job. These checks supplement periodic sampling.

In Pi mode, active low bits of `get_throttled`, missing sensor readings or
temperatures outside the open interval 0–75°C stop the job. Historical
upper bits alone do not. Normal readings are logged about every 30 seconds.
The guard checks again before returning the worker status. Lock contention
(75), a changed source (76) and a blocked deletion plan (77) are distinct
from failure. The sync service accepts all three as handled outcomes and
the audit accepts 75 and 76. A stable checksum discrepancy still fails.
Windows hashing reports a missing file by index over stdout. The SSH caller
captures stderr to prevent XML and encoded commands reaching the journal.
SFTP-only audits recheck inventory after a read failure to detect churn.

### The controller decides how fast a Pi transfer may run

[adaptive.py](../scripts/adaptive.py) runs inside the worker for each live
Pi copy or sync. It launches one transfer with two checkers and multithreaded
streams disabled. It uses a random per-process credential to control rclone
on loopback port 15572. The listener exists only during that process.

| CPU reading | Ceiling in MiB/s |
| --- | ---: |
| Below 60°C | 8 |
| 60 to below 64°C | 6 |
| 64 to below 67°C | 5 |
| 67 to below 69°C | 4 |
| 69 to below 71°C | 3 |
| 71 to below 73°C | 2 |
| 73 to below 75°C | 1 |
| 75°C or above | Stop |

The initial rate is at most 5 MiB/s. Every ten seconds the controller reads
statistics and temperature, applies reductions immediately and confirms
the configured byte rate. Increases require 60 seconds of samples at least
2°C below the lower edge of the current band. Each increase is one step.
For example, 68°C reduces a 5 MiB/s transfer to 4. Returning to 66°C holds
it there. Staying at or below 65°C for a minute allows 5 again.

A log line's `actual` describes the preceding interval. `limit` describes
the new setting. `bytes` starts over with each rclone process. A reported
transfer error or lost control connection aborts the child.

### Verification work and rest intervals

Verification uses the same temperature bands and cooldown. In ascending
temperature order the target duty percentages are 100, 80, 65, 50, 35,
20 and 10. Each pass starts at 65% or lower and samples about every three
seconds. At 75°C or an active power fault the safety check aborts the job.

The Pi runs one rclone checker for baseline `check --download` and SFTP
`hashsum --download`. Within each half-second period the worker suspends
only its comparison child with SIGSTOP during the rest interval and resumes
it with SIGCONT. The guard continues monitoring independently. A final sensor
check follows a successful child exit before the baseline marker can be written.
The worker spools captured hash output to a temporary file to avoid blocking
on a full pipe.

For local SHA-256 comparisons, a shared budget spans the files in a batch.
The worker checks the budget between 256 KiB reads so it can rest mid-file.
Blocking disk reads and scheduling delays can change the effective duty.
Windows PowerShell hashing and non-Pi verification are unchanged.

## Scheduling, recovery and test boundaries

The [audit timer](../systemd/backup-audit.timer) uses
`integrity.full_check_calendar` in periodic mode. Its [service](../systemd/backup-audit.service)
runs the guard with `audit`. It is ordered after a simultaneous sync, and
waits for the shared run lock before listing any files. Other jobs still
refuse overlap. The audit reads common files on both hosts, checks source
inventory again, and logs path differences. It never invokes reconciliation.
In every-sync mode the installed audit timer is dormant and only the sync
timer is selected. The manual audit command is available in either mode.

The [sync timer](../systemd/backup.timer) is a template. During installation and
when enabling sync, [schedule.py](../scripts/schedule.py) reads
`schedule.on_calendar` and checks the expression with the host's
`systemd-analyze calendar`. Without the section it uses minutes 00 and 30.
Only a single calendar line is substituted. A changed schedule requires
an inactive timer. The command checks the installed template, installs the
rendered timer and reloads systemd before activation. The preview reads
TOML while `systemctl list-timers` reports the active schedule.
Persistent timers permit a catch-up invocation when activated.
Systemd coalesces starts of the same active oneshot. The guard keeps its
kernel monitor alive during 60, 300 and 900 second backoffs. It requires a
recognized network error and worker exit 1. Before relaunch it checks the
configuration, timer, devices and sensors. The worker reacquires the run
lock and performs fresh validation. Exhausted scheduled network retries
return 78. Hard scheduled failures create `/var/lib/linux-backup/sync-hold`.
Subsequent ticks return 77 until an explicit schedule restart clears it.
The temporary countdown lives in `/run/linux-backup/retry.json`.

[The recovery test](../scripts/tests/test_backup.py) exercises real local rclone
operations in a temporary tree. [Controller tests](../scripts/tests/test_adaptive.py)
exercise simulated time and a real rate change on a local file. Neither proves
that a production dataset is recoverable. File copies do not preserve a
complete Windows installation, open application state or independent
off-device history. See the [restore walkthrough](users-guide.md#restore-a-file)
for an operator check.
