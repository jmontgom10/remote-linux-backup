# MONTGOMERY-DESK backup

The Pi pulls from `D:\pi-nas-sync` via SFTP. The systemd timer runs
every 30 minutes. The mirror belongs in
`/mnt/nas-storage/backups/MONTGOMERY-DESK/current`. Keep deleted and
replaced files under sibling `history` for 30 days from archival time.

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

Under /mnt/nas-storage/backups/MONTGOMERY-DESK look in current first, then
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

