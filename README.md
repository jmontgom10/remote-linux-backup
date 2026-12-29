# MONTGOMERY-DESK backup

The Pi pulls from `D:\pi-nas-sync` via SFTP. The planned systemd timer runs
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

## Deployment status

rclone is installed. The destination parent is private to jordan.
The timer, live mirror and history cleanup are pending. Before enabling
deletion, test a restore, missing source, empty source, mass deletion
and missing drive with disposable data. Check that a second run cannot
overlap an active transfer.
