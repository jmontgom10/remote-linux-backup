# Remote Linux Backup

**Stage 5E.3.1** adds [benchmark previews and instrumentation](doc/v2/benchmark.md).
Only the separately authorized, time-limited B01 foreground trial is supported.

**Version 2 · Stages 5E.1 and 5E.2** add a [bounded pipeline](doc/v2/pipeline.md) to [guarded staging and recovery](doc/v2/publication.md)
as a separate library. [Read-only backup-plan](doc/v2/planning.md) and
[standalone source verification](doc/v2/integrity.md) remain available
alongside [SQLite catalogs](doc/v2/database.md) and [multiple devices](doc/v2/phase-2.md).
Integration with live jobs, replication and rolling scrubs remain [planned](doc/v2/README.md).
Run `python3 scripts/version.py` to identify a checkout. Existing installations
can keep using the instructions below and [legacy template](backup.example.toml).

- [User's guide](doc/users-guide.md) walks through setup, first backup,
  scheduling, troubleshooting and restoring a file.
- [Design and architecture](doc/architecture.md) traces the services and
  scripts from command entry to disk, including safeguards and throttling.

A Linux server pulls Windows folders over SFTP. Each configured pair has a
current mirror and 30 days of history on the same drive. A second independent
copy is still needed for drive failure.

## Requirements

Sync [recognizes file and folder moves](doc/users-guide.md#reorganize-files)
within each pair. It compares SHA-256 on both hosts before renaming local
files. This requires Windows PowerShell over SSH and Linux renameat2.
For SFTP-only accounts set `track_moves = false` under `[remote]`.

Use a trusted, persistent checkout on a Linux host with systemd, Bash, sudo,
Python 3.11+, util-linux, OpenSSH tools and rclone with SFTP support. Run
as the account that owns the backups, not root. The installer can install
missing Python, util-linux and rclone via apt. On other distributions install
those dependencies first. The service uses /usr/bin/python3 and the
systemd-journal group. Pi monitoring additionally requires vcgencmd and
/sys/class/thermal/thermal_zone0/temp. No Pi tools are needed by default.

## First installation

1. Configure a Windows SFTP account with read access to the selected folders.
   Set up unattended SSH key authentication. Verify the server fingerprint
   independently and pin it in known_hosts. Test SFTP as the Linux user.
2. Mount a local filesystem with a stable UUID. Run
   `findmnt -no UUID --mountpoint /your/mount`. Create a dedicated writable
   storage root below it. Use simple absolute paths without spaces for the
   checkout, mount and root. Windows folders may contain spaces.
3. From the checkout run `cp -n backup.example.toml backup.toml`.
   Edit the local file. Never commit private keys or host settings.
   Repeat [[pair]] for each source. Destinations are dedicated, non-overlapping
   directories under the root, each containing current and history.
   Set raspberry_pi = true only on compatible hardware. Optional extra
   mounts are also required to remain connected throughout jobs.
4. Run `./scripts/install.sh`. It validates the settings, renders systemd
   units, links commands into /usr/local/bin and leaves the timer disabled.
   The checkout must remain in place. Rerun after changing storage paths
   or service templates. One installation per host is supported.

## Operator workflow

Run these commands as the installing user. Keep Windows awake during transfers.
The commands use sudo for systemctl. If needed, authenticate with sudo -v first.

After installation, `start-sync` arms the schedule and queues pending
baselines immediately in the background. Follow `journalctl -fu backup.service`.
Each scheduled run checks for unfinished pairs. No mirror removals can run
until every enabled pair has passed baseline verification. A conflicting
source identity requires manual review.
See [first backup](doc/users-guide.md#run-your-first-backup) for recovery
and the optional manual copy workflow.

| Command | Effect |
| --- | --- |
| python3 scripts/backup.py list | Show enabled sources and destinations |
| backup-status | Live read-only [80×24 dashboard](doc/users-guide.md#backup-status-dashboard) with storage, transfer and event views |
| backup-status --once | Print a single snapshot. Use `--json` for automation. |
| ./scripts/preview.sh | Simulate a copy without transferring content |
| start-backup | Start or resume a background copy without removing destination-only files |
| stop-backup | Stop a copy or verification |
| start-backup --verify | Start or resume a full baseline comparison at file boundaries |
| start-sync --once | Initialize pending pairs, then run one mirror pass without enabling timers |
| start-sync --check-once | Run a read-only SHA-256 audit without enabling timers |
| start-sync --schedule | Preview the configured calendars without enabling them |
| start-sync | Enable persistent timers and queue unfinished baselines immediately |
| stop-sync | Disable both timers and stop automatic initialization, sync and audit workers |

With smartmontools installed, [SMART monitoring](doc/users-guide.md#smart-drive-monitoring)
reads enrolled drives every ten minutes. For an existing checkout run
`bash scripts/install-smart.sh` to enable only the health collector.
View temperatures and health with `backup-status` and press **2** for details.

The optional [schedule section](doc/users-guide.md#choose-a-sync-schedule)
in `backup.toml` sets one calendar for all enabled pairs. Without it, sync
defaults to every half hour. Stop sync before editing, preview the new
schedule and run `start-sync` to apply it. No reinstall is needed.

For [periodic verification](doc/users-guide.md#independent-checksum-schedule),
upgrade once with `./scripts/install.sh` to install the additional units.
The following example runs lightweight syncs every half hour and checks all
file contents on Sundays. Both calendars use server time by default.

```toml
[schedule]
on_calendar = '*-*-* *:00,30:00'

[integrity]
mode = 'periodic'
full_check_calendar = 'Sun *-*-* 02:00:00'
```

The audit reports differences in `journalctl -u backup-audit.service`.
It never repairs files or changes verification markers.

A missed timer tick can cause immediate execution on activation.
Recognized connection failures get three retries after 1, 5 and 15 minutes.
See [automatic recovery](doc/users-guide.md#automatic-recovery) for safety holds.
After an interruption, repeat `start-backup --verify` with timers stopped.
Unchanged completed matches in the interrupted pair can be reused. A file
in progress starts over. See [resuming verification](doc/users-guide.md#resuming-verification).

Copy and verification never enable scheduling. Stop both jobs before editing
settings or pulling updates. Reverify after changing source identity or paths.

Use `systemctl status backup-baseline backup-verify backup.service backup.timer`.
A running oneshot shows activating. Look for successful completion in
`journalctl -u backup-baseline -u backup-verify -u backup.service`.
On Windows use `.\scripts\status.ps1 -Server user@host -Identity path-to-key`
or set BACKUP_SERVER and BACKUP_IDENTITY in your session.

## Safety and recovery

Pairs run sequentially. A fault halts the job without rolling back completed
pairs. Empty sources, wrong mounts, unverified syncs and overlapping jobs
are refused. Without an integrity section, sync compares hashes for equal-size files, including edits
with preserved timestamps. Each host reads the candidate bytes on every run.
SFTP-only mode streams those bytes over the network. By default sync stops before
deleting more than 5% of files rounded down, minimum one and maximum 100.
Replacements are archived but do not count against that limit. Inspect
unexpected destination-only files before verification. Interrupted files
may transfer again. See [deletion review and approval](doc/users-guide.md#review-protected-deletions)
for the optional `[deletion]` budget and how to approve one reviewed batch.
After upgrading, run `stop-sync` and `./scripts/install.sh` to refresh the
worker exit status rules. Scheduling stays disabled.

To restore, stop sync and copy the desired file from current or
history/<UTC-run-time>/<relative-path> to a separate location for inspection.
Expired history is removed on successful sync runs. Never repurpose a
destination for an unrelated source.

Pi mode uses adaptive bandwidth for copies and syncs. It starts at up to
5 MiB/s, adjusts between 1 and 8 MiB/s, and stops at 75 C or on active
power faults. It uses authenticated loopback RPC on port 15572. Pi verification
and local SHA-256 hashing adapt their work and rest intervals to CPU temperature
under the same safety cutoff. Mount checks and kernel error monitoring remain
active without Pi mode.

## Updates and removal

Before migrating an older checkout with tracked backup.toml, save a private
copy outside the checkout before pulling. Use the new example to populate
remote, storage and monitor settings and append the saved pair definitions.
Local changes to previously tracked files must be reconciled before pulling.

Stop jobs, run `git pull --ff-only` and rerun the installer to update.
Run `./scripts/uninstall.sh` before removing or moving a checkout. It stops
the jobs and removes the installed units and command links. It leaves
backup data, configuration, checkout and shared packages in place.
