#!/bin/bash
set -euo pipefail
mount=/mnt/nas-storage
dest=$mount/backups/MONTGOMERY-DESK/current
[[ $(findmnt -nro UUID --mountpoint "$mount") == 68683945-aaf8-447a-a171-dbce970aa04a ]] || {
    echo "Expected NAS drive is missing" >&2
    exit 1
}
export RCLONE_CONFIG_DESK_TYPE=sftp
export RCLONE_CONFIG_DESK_HOST=montgomery-desk
export RCLONE_CONFIG_DESK_USER=jordan
export RCLONE_CONFIG_DESK_KEY_FILE="$HOME/.ssh/id_ed25519"
export RCLONE_CONFIG_DESK_KNOWN_HOSTS_FILE="$HOME/.ssh/known_hosts"
export RCLONE_CONFIG_DESK_DISABLE_HASHCHECK=true
export RCLONE_CONFIG_DESK_SHELL_TYPE=none
source_dir='desk:/D:/pi-nas-sync'
rclone size --config /dev/null "$source_dir"
rclone copy --config /dev/null --dry-run --create-empty-src-dirs --stats-one-line --stats-log-level NOTICE "$source_dir" "$dest"
