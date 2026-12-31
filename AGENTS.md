# Backup server access

On MONTGOMERY-DESK, run Windows tasks locally in PowerShell. For Pi tasks use Windows OpenSSH with the dedicated key. Check connectivity with this read-only command.

```powershell
ssh.exe -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes -o ConnectTimeout=6 -i "$HOME\.ssh\montgomery_pi_nas" jordan@pi-server "hostname && id -un && uname -m"
```

If the short name does not resolve, retry with `jordan@pi-server.local` using the same SSH options. If the restricted shell cannot resolve the server or reach SSH, request network access through the available approval mechanism and retry from Windows. Verify the returned host is pi-server and the account is jordan before making changes. Keep host key checking enabled. Never print private keys or request passwords in chat. The key has forwarding and PTY allocation disabled. Use noninteractive commands and do not assume sudo access.

# Key directories

This project will be written on the `MONTGOMERY-DESK` Windows Desktop, then deployed on the `pi-server` remote Linux server. There are two directories where changes should be made.

Windows Code Directory: `C:\Users\Jordan\Projects\pi-nas-backup\scripts`

This is the directory where all functional code should be written, staged, committed, and pushed to the GitHub server.

Windows Test Data Directory: `D:\test-backup-data`

This is the directory where a small set of test data can be created and experimented with.

Linux Working Directory: `/home/jordan/apps/linux-backup`

This is the directory where you should issue a `git pull` command to fetch the latest changes. You should also run the scripts and commands and start services from this directory.

Linux Test Backup Directory: `/mnt/storage-hdd01/backups/MONTGOMERY-DESK/test-backup-data`

This is the directory where the Windows Test Data Directory should be mirrored.

# Development cycle

Follow these steps for implementing code changes:

1. Always write code to the `MONTGOMERY-DESK` system only
2. Stage the changes, write a commit message, and push those changes to the GitHub server
3. Pull those changes from the GitHub server onto the `pi-server` system
4. Run whatever commands need to be run for testing.

This will give me a clean, clearly documented, publicly accessible git repository I can deploy on *any* linux server.

# Versioning rules

As appropriate, update the version number in the `VERSION` file by these rules

| Component   | Meaning                                         | Example         |
|-------------|-------------------------------------------------|-----------------|
| Major       | Breaking architectural or compatibility changes | `3.0.0`         |
| Minor       | Backward-compatible functionality               | `2.1.0`         |
| Patch       | Compatible bug fixes                            | `2.0.1`         |
| Development | Unreleased functionality                        | `2.0.0-dev`     |
| Revision    | Automatically advances with Git commits         | `rev.38`        |
| Commit ID   | Identifies the exact source revision            | `gd65161220c70` |