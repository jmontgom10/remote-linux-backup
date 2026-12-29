$ErrorActionPreference = 'Stop'
ssh.exe -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes -o ConnectTimeout=6 -i "$HOME\.ssh\montgomery_pi_nas" jordan@pi-nas "hostname && id -un && uname -m"
if ($LASTEXITCODE) { throw 'Pi unreachable' }
ssh.exe -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes -o ConnectTimeout=6 -i "$HOME\.ssh\montgomery_pi_nas" jordan@pi-nas "systemctl show pi-backup-baseline pi-backup-activate pi-backup.timer pi-backup.service -p Id -p ActiveState -p Result -p NextElapseUSecRealtime; journalctl -u pi-backup-baseline -u pi-backup-activate -u pi-backup.service -n 18 --no-pager"
