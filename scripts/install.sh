#!/bin/bash
set -euo pipefail
base=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$base"
user=$(id -un)
[[ $EUID != 0 ]] || { echo 'Run as the backup account with sudo access.' >&2; exit 1; }
if [[ ! -f backup.toml ]]; then
    install -m600 backup.example.toml backup.toml
    echo 'Created backup.toml. Edit it and rerun this installer.'
    exit 1
fi
command -v systemctl >/dev/null
getent group systemd-journal >/dev/null
if ! command -v rclone >/dev/null || ! command -v python3 >/dev/null || ! command -v findmnt >/dev/null; then
    command -v apt-get >/dev/null || { echo 'Install python3, rclone and util-linux first.'; exit 1; }
    sudo apt-get update
    sudo apt-get install -y python3 rclone util-linux
fi
python3 -c 'import tomllib' || { echo 'Python 3.11+ required'; exit 1; }
chmod 600 backup.toml
config=$(PYTHONPATH=scripts python3 -c '
from settings import ROOT, MOUNT, REMOTE
from backup import drive, pairs
from guard import sensors, devices
from pathlib import Path
import re
drive()
devices()
sensors(False)
pairs()
for k in ("key","known_hosts"):
    with Path(REMOTE[k]).open("rb"): pass
for p in (ROOT,MOUNT):
    if not re.fullmatch(r"/[a-zA-Z0-9_./-]*",str(p)): raise SystemExit("Unsupported systemd path")
print(MOUNT, ROOT)')
read -r mount root <<< "$config"
[[ $base =~ ^/[a-zA-Z0-9_./-]+$ && $user =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ ]] || exit 1
if systemctl is-active --quiet pi-backup.timer pi-backup.service pi-backup-baseline.service pi-backup-verify.service; then
    echo 'Stop existing backup and sync jobs before installation.'
    exit 1
fi
if [[ ! -d $root ]]; then mkdir -p -m 700 "$root"; fi
[[ -w $root ]]
stage=$(mktemp -d)
trap 'rm -f "$stage"/pi-backup*.service "$stage"/pi-backup.timer; rmdir "$stage"' EXIT
for file in systemd/*.service systemd/*.timer; do
    sed -e "s|@BASE@|$base|g;s|@USER@|$user|g;s|@MOUNT@|$mount|g;s|@ROOT@|$root|g" "$file" > "$stage/${file##*/}"
done
systemd-analyze verify "$stage"/*
for name in start-backup stop-backup start-sync stop-sync; do
    dst=/usr/local/bin/$name
    if [[ -e $dst && $(readlink -f "$dst") != "$base/scripts/$name" ]]; then
        grep -q 'pi-backup' "$dst" || { echo "Refusing to replace $dst"; exit 1; }
    fi
done
sudo install -m644 "$stage"/* /etc/systemd/system/
for name in start-backup stop-backup start-sync stop-sync; do
    sudo ln -sfnT "$base/scripts/$name" "/usr/local/bin/$name"
done
legacy=/etc/systemd/system/pi-backup-activate.service
if [[ -f $legacy ]] && grep -q 'Enable verified backup schedule' "$legacy"; then
    sudo rm -- "$legacy"
fi
sudo systemctl daemon-reload
sudo systemctl disable --now pi-backup.timer
echo 'Installed. Scheduling disabled.'
