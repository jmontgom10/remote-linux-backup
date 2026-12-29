# Backup server access

On MONTGOMERY-DESK, run Windows tasks locally in PowerShell. For Pi tasks use Windows OpenSSH with the dedicated key. Check connectivity with this read-only command.

```powershell
ssh.exe -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes -o ConnectTimeout=6 -i "$HOME\.ssh\montgomery_pi_nas" jordan@pi-nas "hostname && id -un && uname -m"
```

If the restricted shell cannot resolve pi-nas or reach SSH, request network access through the available approval mechanism and retry from Windows. Verify the returned host is pi-nas and the account is jordan before making changes. Keep host key checking enabled. Never print private keys or request passwords in chat. The key has forwarding and PTY allocation disabled. Use noninteractive commands and do not assume sudo access.