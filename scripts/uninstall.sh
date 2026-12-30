#!/bin/bash
set -euo pipefail
base=$(cd "$(dirname "$0")/.." && pwd -P)
dir=/etc/systemd/system
for name in pi-backup pi-backup-verify pi-backup-baseline; do
    grep -Fxq "WorkingDirectory=$base" "$dir/$name.service" || {
        echo "Installation does not belong to $base"; exit 1; }
done
sudo systemctl disable --now pi-backup.timer
sudo systemctl stop pi-backup.service pi-backup-verify.service pi-backup-baseline.service
for name in start-backup stop-backup start-sync stop-sync; do
    dst=/usr/local/bin/$name
    if [[ $(readlink "$dst") == "$base/scripts/$name" ]]; then sudo unlink "$dst"; fi
done
sudo rm -- "$dir"/pi-backup{,-verify,-baseline}.service "$dir/pi-backup.timer"
sudo systemctl daemon-reload
echo 'Removed services and commands. Checkout, settings, dependencies and backup data retained.'
