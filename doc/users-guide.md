# Remote Linux Backup user's guide

[Architecture](architecture.md) · [Project overview](../README.md) · [Configuration template](../backup.example.toml)

Use this guide to pull ordinary files from Windows into a Linux mirror.
**Start with a small folder containing at least two disposable files.**
A sync can remove files from the mirror. Keep an independent copy of
important data, including anything you intend to restore.

[Setup](#set-up-the-two-computers) · [Configuration](#configure-the-checkout) ·
[First run](#run-your-first-backup) · [Commands](#command-reference) ·
[Monitoring](#monitor-a-job) · [Recovery](#restore-a-file) ·
[Troubleshooting](#troubleshooting) · [Maintenance](#update-or-uninstall)

## Set up the two computers

**On Windows**, create your test folders, enable an OpenSSH server with
SFTP, and grant a dedicated account read and list access to the selected
folders. Make sure the Linux host can reach SSH on port 22. The application
does not configure the Windows service, user permissions or firewall.
Keep the desktop awake for the entire job, including verification. Locking
the screen is fine if the computer stays awake.

**On Linux**, use the ordinary account that will run the service. It needs
sudo access for installation and service control. The server needs Bash,
Git, systemd with a systemd-journal group, OpenSSH client tools, Python
3.11 or newer at `/usr/bin/python3`, util-linux and rclone with SFTP support.
Pi monitoring also needs `vcgencmd` and the CPU thermal sensor. The installer
can install missing Python, util-linux and rclone on apt-based systems. On
other systems install them first. Use one checkout per host.

### Establish unattended SFTP access

If you already have a working key, reuse its path below. Otherwise choose
an unused filename and create a dedicated key as the Linux service user.

```bash
ssh-keygen -t ed25519 -f ~/.ssh/backup_reader
```

Install only the public `.pub` file contents for the Windows account in
the authorized keys file used by its SSH server. Keep the private key on
Linux. The service must be able to use it without a passphrase prompt.
The software does not configure an agent for you.

Before accepting the host for the first time, compare the fingerprint
shown by SFTP with the fingerprint obtained independently from the Windows
host. For example, an administrator can display the Ed25519 fingerprint
on Windows using PowerShell.

```powershell
ssh-keygen.exe -lf "$env:ProgramData\ssh\ssh_host_ed25519_key.pub"
```

Use the same hostname and key in the following Linux checks and in TOML.
Substitute your account and hostname. If a different key type is offered,
check that key's fingerprint before accepting it.

```bash
sftp -i ~/.ssh/backup_reader backup-reader@desktop.example.org
```

At the SFTP prompt, run `ls /D:/Test/notes` and then `bye`. Confirm that
a new session works unattended with host key checking enabled.

```bash
printf 'ls /D:/Test/notes\n' | sftp -b - -oBatchMode=yes \
  -oStrictHostKeyChecking=yes -oIdentitiesOnly=yes \
  -i ~/.ssh/backup_reader backup-reader@desktop.example.org
```

### Prepare Linux storage

Use an already mounted local filesystem with a stable UUID. In this guide
the mount is `/srv/backup`. Substitute the actual mount everywhere. Check
that the output identifies the intended disk before creating any folder.

```bash
findmnt -o TARGET,SOURCE,UUID,OPTIONS --mountpoint /srv/backup
df -h /srv/backup
```

Record the filesystem UUID. Make the mount persistent across reboots and
choose a dedicated writable root below it. For a **new** root only, an
administrator can create it for the current account with the following command.

```bash
sudo install -d -m 700 -o "$(id -un)" -g "$(id -gn)" /srv/backup/mirrors
```

Allow room for the current copy and replaced or deleted versions. Keep this
root outside the checkout. Use simple paths containing letters, numbers,
slashes, dots, underscores and hyphens for the mount, root and checkout.
Do not use symlinks for backup destinations.

## Configure the checkout

To preview changes on a schema 2 test pair without starting a backup,
see [backup-plan](v2/planning.md). This command requires a separate schema 2
review file if your active installation uses the single-storage format.

To exercise [staging and interrupted publication](v2/publication.md) safely,
run `./scripts/run-tests.sh -k Publication` in the Linux checkout. These
tests use disposable pairs. The installed commands still use the existing engine.

This guide covers the legacy single-storage format. See the
[Phase 2 guide](v2/phase-2.md) for multiple devices and safe configuration previews.
Do not copy its example into this checkout's active configuration.

On a new server, choose a permanent location and run the following commands.
On an existing installation, change into its checkout and preserve its
private configuration. All subsequent Linux examples assume this directory.

```bash
git clone https://github.com/jmontgom10/remote-linux-backup.git
cd remote-linux-backup
cp -n backup.example.toml backup.toml
chmod 600 backup.toml
nano backup.toml
```

Only `backup.toml` in the **Linux checkout** configures the running server.
The template is tracked in Git. The private file is ignored. Back it up
separately. Use single quotes around Windows paths to preserve backslashes.

```toml
[remote]
host = 'desktop.example.org'
user = 'backup-reader'
key = '~/.ssh/backup_reader'
known_hosts = '~/.ssh/known_hosts'

[schedule]
on_calendar = '*-*-* *:00,30:00'

[storage]
mount = '/srv/backup'
uuid = 'replace-with-the-UUID-from-findmnt'
root = '/srv/backup/mirrors'

[monitor]
raspberry_pi = false
# extra = [{ mount = '/srv/media', uuid = 'another-filesystem-UUID' }]

[[pair]]
enabled = true
source = 'D:\Test\notes'
destination = '/srv/backup/mirrors/notes'

[[pair]]
enabled = false
source = 'D:\Test\photos'
destination = '/srv/backup/mirrors/photos'
```

| Field | What to enter |
| --- | --- |
| `remote.host` and `remote.user` | The Windows host and SFTP login that worked above. All pairs use the same account. |
| `remote.key` and `remote.known_hosts` | Linux paths to the private key and the file containing the trusted Windows host key. A leading tilde means the service user's home. |
| `storage.mount` and `storage.uuid` | The exact Linux mount point and filesystem UUID, independent of device letters. |
| `storage.root` | Dedicated directory below the mount. The service receives write access here. |
| `monitor.raspberry_pi` | Set true only with functioning Pi sensors. Enables hardware checks, adaptive transfers and temperature-controlled verification. |
| `schedule.on_calendar` | Optional systemd calendar shared by all enabled pairs. See [schedule examples](#choose-a-sync-schedule). |
| `monitor.extra` | Optional array of additional mount and UUID records. Every listed disk becomes mandatory for guarded jobs, even when no files go to it. |
| `pair.enabled` | Boolean true or false, without quotes. At least one pair must be enabled. |
| `pair.source` | Absolute Windows folder including drive letter. Use a folder below the drive root. |
| `pair.destination` | Linux directory relative to `storage.root` or an absolute path within it. For example, `'nas-backup'` creates a pair under the configured root. Use forward slashes. |

With the storage volume mounted, run `python3 scripts/backup.py list` to
inspect the resolved paths even before the storage root exists. Installation
creates the writable root. The first baseline copy creates missing pair
directories and their `current` and `history` folders. An existing mirror
still requires successful verification before sync.

Repeat the entire `[[pair]]` block for each folder. Active destinations
must not overlap. For example, `mirrors/notes` and `mirrors/photos` can run
together. `mirrors` and `mirrors/notes` cannot. Never reuse an existing pair's
directory for unrelated content. A pair can use the storage root itself
only when it is the sole enabled pair.

### Install and inspect

```bash
./scripts/install.sh
python3 scripts/backup.py list
./scripts/preview.sh
```

The installer must run as the regular account. It invokes sudo where needed.
If the private file was missing it creates a template and exits. Edit it
before rerunning. Success leaves scheduling disabled. Confirm every listed
source and destination before proceeding. Preview simulates a copy, including
remote access. It does not verify file contents or forecast mirror deletions.

## Run your first backup

### Automatic setup

After installation, inspect the enabled folders and choose a startup command.

```bash
python3 scripts/backup.py list
start-sync
```

Use `start-sync --once` instead if you want a single real sync without
enabling timers. Both commands can start large transfers immediately.
Keep Windows awake. Scheduled startup runs in the background and returns
when systemd accepts the request. A fresh full check reads all source bytes
even with periodic audits configured. Watch `backup-status` or
`journalctl -fu backup.service`. For `--once`, keep the command running
and follow initialization with `journalctl -fu backup-initialize`.

Each enabled pair with no verification record gets a non-deleting copy
followed by a full comparison. Files left by an interrupted copy can be
reused. Copy can replace same-path files and archive their old versions.
Check that an existing unverified folder belongs to your chosen source.
Destination-only files remain in place and prevent verification. Resolve
any differences before retrying. Already verified pairs skip both steps.

If a saved identity conflicts with the configured host, account or source,
startup stops before copying any pair. Check the configuration. For a
different dataset choose a new destination. If the new identity is deliberate
and both trees already match, run `start-backup --verify` manually after
reviewing every enabled pair. Do not delete markers to bypass a conflict.

`start-sync` enables the configured timers and immediately queues a job
if any pair needs a baseline. If the sync timer is already active and idle,
the same command can trigger a pending baseline without changing the schedule.
Each tick checks for unfinished copies, including after a reboot. No mirror
deletions are allowed until all pairs pass verification. Newly verified pairs
skip their redundant mirror pass on that tick. Other verified pairs can sync.
Audits skip unverified plans. The one-shot variant waits for verification
and then runs a mirror pass including eligible deletions without arming timers.
Use `stop-sync` before adding pairs or changing the schedule and then rerun
`start-sync`. To interrupt initialization from another terminal, use
`stop-sync`. Rerun the original command to resume unfinished pairs.

### Automatic recovery

For a recognized connection failure (for example, a refused connection,
network timeout or connection reset), scheduled sync, automatic initialization,
manual baseline copy and manual verification can restart up to three times.
Delays are **1, 5 and 15 minutes** after successive failures. The guard keeps
checking hardware during the wait. Each retry restarts the worker with fresh
inventories. Matching completed files can be reused. A partially transferred
file may start over. The dashboard displays the retry number and countdown.

When connection retries run out, a scheduled job exits with code 78 and a
future calendar tick can retry. Manual jobs stay stopped. Use `stop-sync`
to cancel an automatic job and its timers, or `stop-backup` for a manual
baseline. Neither command schedules a restart. A deliberate stop, a busy
lock, a blocked deletion, a read-only audit or a manual deletion approval
never triggers a timed retry.

For a hardware fault, failed verification or other unclassified scheduled
worker failure, the guard puts synchronization on hold. The timer can still
be active while the hold prevents transfers. Inspect `backup-status` and
`journalctl -u backup.service -n 60`. Run `stop-sync`, resolve the cause,
then run `start-sync` to clear the hold and resume. Do not remove markers.

### Reading verification startup progress

On page 1, **Source listing** and **Mirror listing** gather filenames and
sizes. No percentage is available until a listing returns. **Mirror metadata**
reads local file identities. **Windows metadata** reads Windows change times
when PowerShell is enabled. The worker repeats these checks at the end.
The checkpoint first appears after initial metadata collection.

During metadata collection, **Files** counts paths already processed in
this phase. **Batch** and **Attempt** identify the request in flight.
**Batch starts** names its first path. **ETA** covers the current phase
and **Elapsed** covers the whole attempt. The percentage resets at a phase
boundary. Byte progress and thermal duty appear during content comparison.

The journal reports the first, every tenth and last Windows batch and any
retries. Run `journalctl -fu backup-verify` during a manual check. After
60 seconds without a counter or phase change, the guard and dashboard warn.
Large files and slow listings can be quiet for a minute. A warning alone
does not stop the job. Check for advancing counters before intervening.

Windows metadata batches have a 90-second deadline. SHA-256 batches have
one hour to accommodate large files. Each local SSH call allows another
ten seconds. A timeout or recognized transient connection failure retries
the affected batch twice, after two and five seconds. Missing files, rejected
credentials or invalid replies require fixing the cause. If retries run out,
review the journal and address the connection before restarting. New attempts
refresh metadata even when saved file comparisons can be reused.

### Resuming verification

For an interrupted manual baseline comparison, keep the timers stopped,
make sure the source is available and stable, then repeat
`start-backup --verify`. You can use `stop-backup` to pause a manual run.
Neither command changes the scheduling safety hold. Resolve any hardware
fault before retrying. For automatic initialization the same checkpoint
is used after the normal non-deleting copy step.

* The pair's private `.verify-progress` file sits beside `current` and
  `history`. A completed match is reusable after a stop, timeout or reboot.
  An interrupted file starts over, even if it was 99% complete. Sudden
  power loss may cost the most recent matches.
* The journal reports how many files and bytes were reused. Page 1 shows
  **VERIFY RESUMED** and includes previous matches. Page 4 gives the reused
  counts. Elapsed time and the ETA rate refer to the current attempt.
* Replaced or changed files lose credit. Missing, extra or differently sized
  files prevent success. No partial checkpoint authorizes synchronization.
  On success the checkpoint is removed. A new explicit verification checks
  successful pairs afresh, including earlier pairs in a multi-pair manual run.
* Keep the source stable. With `track_moves = true`, the Windows account
  needs permission to use PowerShell `Add-Type` for a read-only filesystem
  change-time query. With SFTP only, source changes that preserve size and
  modification time can escape detection during resume. If you suspect such
  edits, with all jobs and timers stopped move **only** `.verify-progress`
  out of that pair's directory and run a fresh comparison.
* Checkpoints apply to baseline verification. Scheduled SHA-256 audits
  start fresh. Jobs interrupted before this feature have no checkpoint.

### Optional manual copy and verification

Use this workflow to inspect a baseline before authorizing synchronization.

1. Run `start-backup`. It queues a background copy and returns immediately.
   Watch `journalctl -fu backup-baseline`. Press Ctrl+C to leave the log
   viewer without stopping the job. Wait for a successful finish.
2. Run `start-backup --verify`. Watch `journalctl -fu backup-verify`
   until the service finishes successfully. This reads both sides in full.
   Budget time for a second read of the Windows dataset. Avoid changing files
   during the check.
3. Run `python3 scripts/backup.py ready`. A successful exit confirms that all
   selected pairs have matching verification records. It does not compare
   files again. If the comparison failed, investigate before going further.
4. On the disposable test source, edit one file and add a second file.
   Run `start-sync --once` and inspect the pair's `current` and `history`.
   Delete one disposable source file, leaving at least one other file,
   and repeat the one-time sync. Practice the restore below.
5. Only when satisfied, run `start-sync` to enable the schedule. Check
   `systemctl list-timers backup.timer` for the next run. To keep manual
   control, skip this step.

**What a completed copy means:** Files already matching by size and
modification time are normally skipped. A copy retains destination-only
files. A subsequent full comparison can therefore fail if the Windows
source changed during an interruption. Inspect those differences before
making any removal decision.

### Content checks during sync

By default both scheduled sync and `start-sync --once` check SHA-256 for equal-size
files even if modification times match. This can read the entire mirror
and source during each run. With PowerShell hashing, only digests need to
travel for unchanged files. With `track_moves = false`, SFTP-only comparisons
download candidate contents to compute hashes. Budget for that traffic.
The guard stays active. Pi mode paces local hashing and SFTP comparisons.

If the source inventory changes during copying, the job stops before the
removal pass. Let the source settle and retry. The final pass can remove
only previously approved filenames. A late change may need the next run.

## Independent checksum schedule

For a large dataset, use frequent metadata-based syncs and a less frequent
read-only audit. On upgrade, stop the old jobs before pulling and run
`./scripts/install.sh` once to install both timers. Installation leaves
both disabled. Edit the Linux checkout's private `backup.toml` while stopped.
Update an existing section rather than adding it twice.
Run `./scripts/start-sync --schedule` before installation to check the private
file and preview both schedules without starting jobs. The test suite uses
a temporary configuration and cannot detect mistakes in your copy.

```toml
[schedule]
on_calendar = '*-*-* *:00,30:00'

[integrity]
mode = 'periodic'
full_check_calendar = 'Sun *-*-* 02:00:00'
```

The first expression sets sync times. The second sets full SHA-256 checks.
Both use the server's time zone unless you specify one, such as UTC.
Allow time for each job and keep Windows awake. A long audit can delay
or prevent an overlapping sync. A missed persistent tick may run on activation.

1. Run `start-sync --schedule` to preview the two calendars while stopped.
2. After baseline verification, use `start-sync --check-once` for a manual
   audit or `start-sync --once` for a manual mirror pass. Neither arms timers.
3. Only when ready, run `start-sync` to activate the configured timers.
   Inspect them with `systemctl list-timers backup.timer backup-audit.timer`.
4. Run `stop-sync` before editing schedules. This stops both jobs as well.
   Preview and activate again to apply changes. To restore the original
   policy, omit the integrity section or specify only `mode = 'every_sync'`
   under it. Only the sync timer will then be enabled.

Periodic sync checks size and modification time and still hashes likely moves.
An edit preserving both metadata values may remain undetected until an audit.
The audit compares relative paths and SHA-256 digests across enabled pairs.
It reports source-only, mirror-only and mismatched paths in
`journalctl -u backup-audit.service` (up to 20 names per category per pair).
Differences cause a failed status. This can include normal pending changes.
Review both versions and preserve any unique copy before repair. For a hidden
edit, updating the intended Windows file's modification time allows the next
sync to notice it. Rerun the audit to confirm. An audit does not repair the
mirror, delete history, stop future timer ticks or establish baseline approval.
Automatic initialization performs initial verification. Use
`start-backup --verify` for an explicit manual comparison.

## Reorganize files

After verifying the baseline, rename files or move folders **within the
same enabled source pair**. Keep the desktop awake and avoid editing the
files during sync. Run `start-sync --once` or let the next scheduled sync
run. Use `journalctl -u backup.service -n 40` to see matched moves, unmatched
deletions and bytes reused. Copy, verification and preview do not move files.

Move detection defaults to on. The configured account must be able to run
Windows PowerShell over SSH and the Pi needs Linux renameat2 support. If
your account is restricted to SFTP, set `track_moves = false` in `[remote]`
to use ordinary sync and the original deletion limit. A hash command failure
stops the job instead of silently transferring a large set of files.

Each computer reads matching-size candidates locally. Only paths and hashes
are exchanged for comparison. This can take time on large disks. An unchanged
file moved to an unused path is renamed locally, without archiving another
copy at the old name. Same-size edits with different hashes are transferred
normally. Moves between pairs, swaps between occupied paths and renaming the
configured source root itself are outside this optimization. True deletions
still use the normal safety limit and history.

## Choose a sync schedule

The initial copy and verification remain manual. The recurring mirror uses
one systemd calendar for all enabled pairs. Older configurations without
`[schedule]` continue to run at minutes 00 and 30 when enabled.

1. Run `stop-sync` before changing a running timer. This also stops an active
   sync, so let it finish first if you want to avoid interrupting it.
2. Edit the Linux checkout's `backup.toml`. Add the following section once,
   for example before the first `[[pair]]`, or edit the existing section.

   ```toml
   [schedule]
   on_calendar = '*-*-* 02:00:00'
   ```

3. Run `start-sync --schedule` to validate the file and see up to five
   upcoming times without changing the installed timer. Check the time zone
   and make sure Windows will be awake. If the timer is already enabled,
   editing the file alone does not replace the active schedule.
4. When ready, run `start-sync` and check `systemctl list-timers backup.timer`.
   No reinstall is needed. An invalid expression prevents activation.
   The timer persists across reboots and may catch up immediately.

| Desired schedule | Value of `on_calendar` |
| --- | --- |
| Every 15 minutes | `'*-*-* *:00/15:00'` |
| Every half hour | `'*-*-* *:00,30:00'` |
| On the hour | `'hourly'` |
| Every six hours starting at midnight | `'*-*-* 00/6:00:00'` |
| Every day at 2 am | `'*-*-* 02:00:00'` |
| Weekdays at 6:30 pm | `'Mon..Fri 18:30:00'` |
| Daily at 2 am UTC | `'*-*-* 02:00:00 UTC'` |

These are wall-clock times on the Linux server unless a time zone is given.
They do not measure elapsed time since the last job finished. Use
`timedatectl` on the server to check its zone. For purely manual use, keep
the timer disabled and run `start-sync --once` as needed.

## Command reference

| Command | When to use it |
| --- | --- |
| `start-backup` | Start or resume a copy of every enabled pair. No automatic verification or timer activation. |
| `start-backup --verify` | Start or resume a separate background comparison. A fresh copy or verification clears prior approval for each processed pair. |
| `stop-backup` | Interrupt the baseline copy or verification. Does not disable the sync timer. |
| `start-sync --once` | Initialize pending pairs and wait for one real mirror pass, including eligible deletions. Leaves timers unchanged. |
| `start-sync --check-once` | Run one read-only audit, leaving both timers unchanged. |
| `start-sync --schedule` | Validate and preview configured calendars without starting a job. |
| `start-sync --review-deletions` | List unmatched removals for every verified pair without syncing. |
| `start-sync --approve-deletions TOKEN` | Run one sync for the reviewed pair with timers off. |
| `start-sync` | Enable timers now and at boot. Queue a background job for pending baselines. |
| `stop-sync` | Disable timers and stop automatic initialization, mirror and audit. Manual backups continue. |
| `python3 scripts/backup.py list` | Show enabled pairs after local validation. |
| `python3 scripts/backup.py ready` | Check the selected verification records. |
| `./scripts/preview.sh` | Dry-run a copy. No source file changes. |

The five installed commands work from any directory. Service controls use noninteractive
sudo. If sudo requires a password, run `sudo -v` in your own terminal first.
The timer follows the configured calendar. It does
not watch files continuously. A long job skips overlapping starts. There is
no wake-on-LAN or instant retry when a sleeping computer returns.

## Review protected deletions

On upgrade, stop the timers and run `./scripts/install.sh` once to update the
systemd service definitions. Installation leaves the timers disabled.
The optional top-level table below shows the defaults for every enabled pair.
Supply all three as whole numbers. The worker multiplies the current file
count by the percentage (0–100), rounds down and clamps the result between
the minimum and maximum. Set all three to zero for manual review of every
unmatched file deletion. Replacements and verified moves have separate rules.

```toml
[deletion]
percent = 5
minimum = 1
maximum = 100
```

With 13 files, two unmatched deletions exceed the default allowance of one.
The affected pair stays unchanged. Earlier pairs may already have completed.
Stop automatic retries before restoring files or approving a change.

```bash
stop-sync
start-sync --review-deletions
```

Check the Windows drive, selected source and destination, and **every proposed
path**. If the loss was accidental, restore the Windows originals and repeat
the review. For intentional over-limit deletions, copy the complete token for
that pair, replacing TOKEN below. Keep Windows files stable during this step.

```bash
start-sync --approve-deletions TOKEN
start-sync --check-once
```

Approval performs a real sync for that pair, including moves, uploads,
archiving and normal history expiry. The check afterward covers all enabled
pairs. Both timers stay off. The token identifies a plan, not a standing
exemption. Review again if inventories, protected files or policy change.
An empty source always stops the job. No token is needed within budget.
The approval job uses `sudo systemd-run` as the backup account, with output
in the terminal. To interrupt that job use `sudo systemctl stop backup-approval.service`.
Completed changes are not rolled back.

## Backup status dashboard

Run `backup-status` as the installing account in an 80-column, 24-row
terminal or larger. No sudo is required. For an existing installation,
rerun `./scripts/install.sh` while jobs and timers are stopped to install
the command and grant the workers access to private status directories.
The installer seeds local sizes once. Scheduling stays disabled.

| Command | Output |
| --- | --- |
| `backup-status` | Live overview, refreshed every second. Redirecting stdout produces one plain snapshot. |
| `backup-status --once` | One plain 80×24 screen suitable for an SSH command or log. |
| `backup-status --interval 5 --no-color` | Refresh every five seconds without colors. |
| `backup-status --json` | One structured snapshot with Unix timestamps, bytes and bytes per second. Protect it like a log containing private paths. |
| `backup-status --help` | Show command options. |

Use **1** for overview, **2** for all configured devices, **3** for dataset
paths and individual success times, **4** for transfer and timer details,
and **5** for alerts and up to 100 recent pair operations. Use arrow keys
to scroll details, **R** to refresh and **Q** to quit. Closing the display
leaves jobs alone. Smaller screens prompt for a resize.

The overview prioritizes active datasets. The first alert replaces the
top divider. Use Events for the rest. Sizes use powers of 1024 (K, M, G
and T). Free space excludes filesystem reservations. USB status reflects
the presence and UUID of configured mounts. Power distinguishes active
undervoltage from past events. Unknown values show as -- or N/A.

To change the warning, urgent and critical disk usage thresholds, supply
three increasing integer percentages in the optional display section of
`backup.toml`. These defaults apply to all monitored devices. Restart the
viewer to reload them. Warnings do not stop or throttle a transfer.

```toml
[dashboard]
storage_percent = [80, 90, 95]
hdd_warning_c = 50
ssd_warning_c = 65
```

## SMART drive monitoring

Install `smartmontools` on the Linux host. The standard installer detects
`/usr/sbin/smartctl`. To add or update just the collector, run the following
from the checkout as the installing account. This leaves backup timers alone.

```bash
bash scripts/install-smart.sh
systemctl list-timers backup-smart.timer
backup-status
```

The collector samples immediately and then every ten minutes. Its timer is
independent of synchronization and the distribution's smartd daemon. Re-run
the SMART installer after changing configured mounts or UUIDs. The dashboard
itself needs no sudo. Refreshing the screen rereads cached results and never
forces a disk query. Use `sudo systemctl start backup-smart.service` for a
manual poll. This still requests standby protection. No self-tests run.

The overview shows the drive's reported health and temperature. Press **2**
and scroll for last poll, last actual sample, driver, counters, wear, spare
capacity and increases since the previous successful reading. **5** lists
all alerts. PASS is the drive's health flag. Temperature and counter warnings
can still apply. A count such as unsafe shutdowns is historical. A positive
change flags a new observation without attributing a cause.

| Display | Meaning |
| --- | --- |
| PASS / FAIL | Current SMART health result |
| SLEEP | The last poll reported standby or sleep. A disk that has since resumed work may still show SLEEP until the next poll. Page 2 shows the poll and last successful reading times. |
| STALE | Last poll older than 11 minutes or the system clock moved backward |
| WARN / ERROR | Partial response or unsuccessful query. Check the service journal. |
| N/A | No enrolled reading, unsupported device or inaccessible cache |

The optional `[dashboard]` temperature settings above are display warnings
in degrees Celsius (1–100). They default to 50 for rotational drives and
65 for solid-state drives. The T7 uses the SSD threshold even if its USB
bridge reports a rotational disk. The viewer warns about falling SSD spare
capacity and increases in error or shutdown counters between samples.
These alerts do not change backup safety cutoffs.
For troubleshooting run `journalctl -u backup-smart.service -n 30`.
Use `bash scripts/install-smart.sh --remove` to remove the collector and
timer. Uninstall retains the cache, which ages out of the live display.

Verified means the source identity matches a previous baseline check.
HEALTHY also requires a recorded good comparison without a known unresolved
failure. Neither proves files have stayed unchanged since the check. Last
success across pairs shows the oldest of their latest successes, or -- if
any enabled pair lacks one. SHA-256 refers to the independent audit.
Per-pair baseline verification times appear on page 3.

Speed on adaptive copies is the measured byte count over the last completed
controller interval (about ten seconds). Limit is the current cap. The rate
can briefly exceed the displayed cap when the cap changes or data arrives
in bursts. Page 4 shows the sampling interval. Other transfers show rclone's
estimate. Rates use binary bytes per second (1 MiB/s = 1,048,576 bytes/s).
The first adaptive reading stays blank until a full sample is available.

Operation and file progress on pages 1 and 4 display tenths of a percent.
`<0.1%` means work has started but rounds below the first tenth. Incomplete
work never rounds up to `100.0%`. A missing total appears as `--`.

During baseline verification, page 1 shows a byte-based progress bar and
ETA for the current pair. **Compared** counts each byte once across the two
copies. **Files** counts completed comparisons separately. A large file can
keep the file count unchanged for many minutes while the byte counter advances.
**Current file** shows the end of a long path so the filename stays visible.
The **File** bar tracks just that file. Page 4 wraps the full path and shows
remaining bytes for the pair. Elapsed time includes inventory and thermal rests.

ETA is estimated time remaining at the average rate since comparison began.
Allow at least ten seconds and some progress for an estimate. It can change
as file sizes, temperature or network conditions change. A SHA-256 audit
estimates only the local mirror pass over shared files. Windows source hashing
can show no filename or ETA. An empty byte total falls back to file progress.
Completion of a bar does not certify a successful verification.

For copies, progress and ETA describe the current transfer phase. The largest
active file appears on the overview. Dataset totals reflect the latest inventory.
Earlier jobs have no retroactive progress or success records. Failures before
a worker starts may appear only in systemd. Check the journal for details.

## Monitor a job

```bash
systemctl status backup-baseline backup-verify backup.service backup.timer backup-audit.service backup-audit.timer
journalctl -u backup-baseline -u backup-verify -u backup.service -u backup-audit.service -n 40 --no-pager
systemctl is-enabled backup.timer backup-audit.timer
```

Read the unit name and most recent timestamps together. A previous failure
can still appear in the journal after a successful retry.

| Display | Interpretation |
| --- | --- |
| `activating (start)` on a worker | The oneshot is running. |
| `inactive` | No worker remains. Check the journal and exit status for the outcome. |
| `SKIPPED` (75) | A lock was busy. The next scheduled run can try again. |
| `INCOMPLETE` (76) | The source changed during processing. No clean verification was established. |
| `BLOCKED` (77) | The deletion policy protected the pair. Review the proposal above. |
| `FAILED` | Inspect the preceding error. A stable audit difference, including a protected mirror-only file, still fails verification. |
| Timer `active (waiting)` | The scheduler is armed. A worker may be idle. |
| Timer `disabled` | It is not enabled at boot. Check active state too, or use `stop-sync` to stop both. |

Run `systemctl show backup.service backup-audit.service -p Id -p ExecMainStatus`
to see the last worker codes. A scheduled worker can exit cleanly from
systemd's perspective while reporting 75, 76 or 77. Manual one-shot commands
return these nonzero codes. None of these outcomes disables a timer.

From Windows, the optional helper uses a **separate Windows-to-Linux SSH
connection**. Set up that key and trusted host entry before using it.

```powershell
.\scripts\status.ps1 -Server 'operator@backup-server' -Identity "$HOME\.ssh\backup_server"
```

Alternatively set `$env:BACKUP_SERVER` and `$env:BACKUP_IDENTITY` before
running `.\scripts\status.ps1`. This reads service state and recent logs.

### Pi performance

Normal temperature messages appear about every 30 seconds. The guard samples
more often and stops at 75°C or an active power flag. Copy and sync start at
up to 5 MiB/s, with adjustments between 1 and 8 MiB/s. A typical transfer
log entry looks like this.

```text
CPU=68.00C limit=4MiB/s actual=4.98MiB/s bytes=52428800 throttled=0x0 USB=ok heat
```

The last interval averaged 4.98 MiB/s. The next limit is 4 because the CPU
warmed up. Byte counts are per transfer process. The [control algorithm](architecture.md#two-independent-monitoring-loops)
explains the thresholds and cooldown.

### Temperature-controlled verification

With `monitor.raspberry_pi = true`, no extra setting is needed. Baseline
verification reads both copies in full across attempts. Scheduled audits, every-sync
checks and move detection also pace SHA-256 work performed on the Pi.
PowerShell hashing on Windows runs independently.

On dashboard pages 1 and 4, **Duty** is the target share of time allowed
for verification work. At 50% the Pi works for roughly 250 milliseconds,
then rests for 250 milliseconds. This percentage describes work time,
not CPU utilization or completion. **Thermal** shows the controller decision.
Verification starts at up to 65% duty. The controller samples about every
three seconds, reduces duty as the CPU heats up and waits a full minute
of cooling before each increase. Look for `Verification CPU=` in the journal.

At 75°C or an active power fault the guard still stops the job. An interrupted
baseline remains unverified. Leave the safety hold in place while investigating.
After the fault is resolved, resume the baseline with `start-backup --verify`.

## Restore a file

1. Run `stop-sync` and `stop-backup` before inspecting versions. Identify
   the pair's configured destination and the original relative path.
2. Look under `current` for the latest mirror. For an older version, locate
   the file under `history`. Each timestamp is in UTC. A folder contains
   only files displaced by that run.
3. Copy the chosen version into a new recovery directory. For example,
   for the notes pair above, substitute an actual timestamp from the listing.

```bash
pair=/srv/backup/mirrors/notes
find "$pair/history" -type f -name 'plan.txt'
recovery=$(mktemp -d "$HOME/recovery.XXXXXX")
cp -p -- "$pair/history/20261229T100000.000000Z/plan.txt" "$recovery/plan.txt"
printf 'Inspect %s\n' "$recovery/plan.txt"
```

4. Inspect the recovered copy. Transfer it back to Windows through an
   authorized file transfer or share, initially under a different name.
   Restore the desired Windows source version before resuming sync. Editing
   only the Linux mirror can cause the next sync to undo the restoration.
5. Run a one-time sync when ready and confirm the file appears under
   `current`. Re-enable scheduling only if desired.

History is pruned after successful syncs once a generation is older than
30 days. Drive loss can destroy the mirror and history together. This is
file recovery, not a Windows system image or a backup of Windows permissions.

## Troubleshooting

| Symptom | What to check before retrying |
| --- | --- |
| Windows slept or SFTP timed out | Wake the desktop, repeat the unattended listing and rerun the interrupted command. Completed files are normally reused. An interrupted file may transfer again. |
| Host key mismatch | Confirm the host and fingerprint independently. Do not disable checking. |
| Wrong drive or missing mount | Stop jobs. Use `findmnt` to confirm every required mount and UUID. Do not write to the empty mount directory. |
| Empty source | Confirm the drive, permissions and source path. The guard against an empty listing also blocks intentionally clearing a mirror. |
| Verification fails | Review differing or extra paths. Preserve unique versions separately. A same-size, same-time mismatch may need targeted replacement before rechecking. |
| Deletion limit exceeded | Inspect source changes and possible missing folders. Follow [review protected deletions](#review-protected-deletions). |
| CPU, voltage, USB or I/O fault | Stop scheduling, inspect `journalctl -k -n 60` and check cooling, power and cables. On a Pi run `vcgencmd measure_temp` and `vcgencmd get_throttled`. Retry only after resolving the cause. |
| Control connection failed | Check for another process using local port 15572 and confirm rclone supports remote control. |
| Busy job or lock | Check active units and wait or use the appropriate stop command. A lock filename can remain after exit. Do not delete lock files to bypass an active job. |
| Changes to configuration have no effect | Check the Linux checkout's private file, installed link targets and service WorkingDirectory. Restart the job after editing. |

For a failed baseline, resume with `start-backup` and verify again afterward.
For a failed scheduled job, disable the timer while diagnosing. A still-active
timer can attempt another run at the next tick. A failure on one pair does
not reverse earlier changes to other pairs.

## Update or uninstall

**Upgrading from the old `pi-backup` names?** Before pulling the rename, run
`stop-sync`, `stop-backup` and `./scripts/uninstall.sh` from the old checkout.
This removes the old units and preserves data and settings. After pulling,
run `./scripts/install.sh` to install the new names. Skip the two stop
commands below if you already uninstalled.

Stop both kinds of work before changing the configuration or updating the
checkout. Save a private copy of `backup.toml` outside the repository first,
especially when upgrading a release that tracked that file.

```bash
stop-sync
stop-backup
git status --short
git pull --ff-only
./scripts/install.sh
python3 scripts/backup.py list
./scripts/preview.sh
```

Resolve local edits before pulling. For an older configuration, use the
current template and migrate your pairs into it. Rerun the installer after
changing the mount, writable root or unit templates. Verify new source
identities before starting sync. Scheduling remains off after installation.

To remove installed commands and services, run `./scripts/uninstall.sh`
from the original checkout before moving it. The uninstaller retains the
checkout, private configuration, SSH material, packages and backed-up files.

### Optional software checks

From the root of the Linux checkout, run `./scripts/run-tests.sh` to execute
the full suite. All tests live in
[the test directory](../scripts/tests/README.md). To run a subset, use
`./scripts/run-tests.sh -k BackupTests` or `./scripts/run-tests.sh -k AdaptiveTests`.
The runner creates a disposable configuration. It uses real local rclone
transfers and simulated sensors, without starting any systemd jobs.
The rate test needs loopback port 15572 free. Run it outside active transfers.
Some cases deliberately trigger errors. Check the final unittest summary
and exit status.
