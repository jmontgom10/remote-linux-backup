# MONTGOMERY-DESK backup

## Manual controls on pi-nas

Run as jordan from any directory. The initial setup selects two small sample
folders. The original D drive pair is disabled. Keep Windows awake during jobs.

| Command | Action |
| --- | --- |
| python3 ~/pi-backup/backup.py list | Show enabled pairs without copying |
| python3 ~/pi-backup/backup.py preview | Preview a copy without writing files |
| start-backup | Start or resume a background copy, keeping destination-only files |
| start-backup --verify | After copying, compare every file by reading both sides |
| stop-backup | Stop a copy or verification |
| start-sync --once | Run one verified mirror pass, leave the timer unchanged |
| start-sync | Enable the persistent timer for :00 and :30, including after reboot |
| stop-sync | Disable scheduling and stop an active sync |

A persistent timer can catch up immediately. A missed source connection fails
that run. The timer tries again on the next scheduled tick. Check completion
with systemctl status pi-backup-baseline or systemctl status pi-backup-verify.
A completed oneshot is inactive with a successful result. Stopping a running job
can produce a failed status. Review journalctl -u pi-backup.service for sync.

## Folder pairs

Run stop-sync and stop-backup before editing. Edit ~/pi-backup/backup.toml
on the Pi. The Windows project backup.toml is a separate template. Repeat
[[pair]] using enabled = true, source and destination. Use single-quoted
absolute Windows paths. The remote is fixed to MONTGOMERY-DESK. Each
destination is a dedicated root containing current and history. Use
non-overlapping subdirectories of /mnt/nas-storage/backups/MONTGOMERY-DESK.
That parent itself is reserved for the original pair when enabled alone.
Never reuse a destination for unrelated files. Changing a source requires
fresh verification. Active pairs run in order and an error stops the job.
Stop on errors and review any destination-only files before verification.
A copy alone cannot reconcile previous deletions. Verify reads at unrestricted
speed with the temperature guard. Copy and sync use adaptive throttling.

Installed scripts live in ~/pi-backup and commands in /usr/local/bin.
Units in /etc/systemd/system use the same paths. The obsolete activation
unit is unused. No successful copy or verification enables scheduling.

## Preview from Windows PowerShell

Run from the project root after checking the Pi identity per AGENTS.md.

```powershell
Get-Content -Raw scripts/preview.sh | ssh.exe -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes -o ConnectTimeout=6 -i "$HOME\.ssh\montgomery_pi_nas" jordan@pi-nas "tr -d '\r' | bash"
```

The preview checks the NAS filesystem UUID and uses the Pi user's existing
SSH key and known hosts. It lists the source and simulates a copy.
Reported transfer totals are estimates. No file contents are verified.

## Deployment and monitoring

Run `./scripts/status.ps1` in PowerShell. The Pi runs scripts/backup.py from
/home/jordan/pi-backup and loads the units in systemd/ from /etc/systemd/system.
The baseline service runs guard.py and backup.py copy only. It never enables
the timer or runs verification. The timer stays disabled pending review.
During copying systemd shows activating. Keep Windows awake. The guard
checks CPU temperature, current power flags and USB identities every few
seconds, logs readings every 30 seconds and watches kernel messages.
At 75 C or on a detected fault, the service stops without restarting.
Check the journal before manual resumption. Completed files are reused.
A partial file may need to transfer again. Verification is still required
before allowing scheduled sync. The configured timer interval is 30 minutes.

For troubleshooting on the Pi use journalctl -u pi-backup-baseline and
journalctl -u pi-backup.service. After resolving a baseline failure, rerun
sudo systemctl start --no-block pi-backup-baseline while the timer is disabled.
Check the logs for errors first. A same-size, same-time mismatch may require
a targeted recopy. Stop scheduling with sudo systemctl disable --now pi-backup.timer.
This does not interrupt an active job.

## Recovery

Under the corresponding destination look in current first, then
history/<UTC run timestamp>/<original relative path>. Copy a version to a
separate location and inspect it before restoring to Windows. The private
directory is accessible to jordan on the Pi. History expires on successful
sync runs after 30 days, measured by archive directory time, not source mtime.
The history shares the same drive and cannot protect against drive failure.

The script refuses an empty source, wrong filesystem UUID, concurrent jobs
and unverified syncs. Deletion preflight allows 5% of existing files rounded
down, minimum one, maximum 100. Larger changes need manual review. Replacements
are archived but do not count against this limit. Routine comparisons use
size and modification time. The Windows SSH account is not proven read-only.
Disposable tests run with python3 test_backup.py in the Pi script directory.


## Adaptive baseline

The production copy uses scripts/adaptive.py with one transfer, two checkers
and multithreaded transfers off. Inventory scans run separately. Every 10 s
the controller sets the limit through an authenticated loopback rclone RPC
endpoint that exists only during the copy. Initial limit is 5 MiB/s or less
if warm. At 60, 64, 67, 69, 71 and 73 C the ceilings are respectively 6, 5,
4, 3, 2 and 1 MiB/s. Below 60 C the ceiling is 8. To raise the rate one step
the CPU must remain at least 2 C below the current band's lower threshold for
60 seconds. The separate guard retains the 75 C stop. No automatic restart.

Use journalctl -u pi-backup-baseline -g 'CPU=|PAUSED' for measurements.
Actual speed covers the preceding sampling interval. Limit is the new setting.
Bytes count this run only. UTC timestamps are embedded in measurement lines.
Run python3 test_adaptive.py for simulated thresholds and cooldown tests.
The timer remains disabled. Copy and sync use this controller.

