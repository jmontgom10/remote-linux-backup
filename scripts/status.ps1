param(
    [string]$Server = $env:BACKUP_SERVER,
    [string]$Identity = $env:BACKUP_IDENTITY
)
$ErrorActionPreference = 'Stop'
if (!$Server -or !$Identity) { throw 'Specify -Server user@host and -Identity path to your SSH key.' }
ssh.exe -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes -o ConnectTimeout=6 -i $Identity $Server "systemctl show pi-backup-baseline pi-backup-verify pi-backup.timer pi-backup.service -p Id -p ActiveState -p Result -p NextElapseUSecRealtime; journalctl -u pi-backup-baseline -u pi-backup-verify -u pi-backup.service -n 18 --no-pager"
exit $LASTEXITCODE
