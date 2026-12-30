param(
    [string]$Server = $env:BACKUP_SERVER,
    [string]$Identity = $env:BACKUP_IDENTITY
)
$ErrorActionPreference = 'Stop'
if (!$Server -or !$Identity) { throw 'Specify -Server user@host and -Identity path to your SSH key.' }
ssh.exe -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes -o ConnectTimeout=6 -i $Identity $Server "systemctl show backup-baseline backup-verify backup.timer backup.service backup-audit.timer backup-audit.service -p Id -p ActiveState -p Result -p NextElapseUSecRealtime; journalctl -u backup-baseline -u backup-verify -u backup.service -u backup-audit.service -n 18 --no-pager"
exit $LASTEXITCODE
