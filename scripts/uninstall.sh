#!/bin/bash
set -euo pipefail

# --- 1. Confirm this checkout owns the services ---
# The unit names are shared across installations on a host. Compare the exact
# WorkingDirectory of all three jobs before stopping anything. A moved checkout
# may require manual reconciliation.
base=$(cd "$(dirname "$0")/.." && pwd -P)
dir=/etc/systemd/system
for name in backup backup-verify backup-baseline backup-audit; do
    grep -Fxq "WorkingDirectory=$base" "$dir/$name.service" || {
        echo "Installation does not belong to $base"; exit 1; }
done

# --- 2. Stop the scheduler before the workers ---
if [[ -f /etc/systemd/system/backup-smart.timer ]] &&
   grep -Fxq "# linux-backup-smart owner $base" /etc/systemd/system/backup-smart.timer; then
    bash "$base/scripts/install-smart.sh" --remove
fi
# Disabling the timer prevents a new scheduled start during removal. Stop any
# existing worker as a separate step because the timer does not own the running
# service process.
sudo systemctl disable --now backup.timer backup-audit.timer
sudo systemctl stop backup.service backup-audit.service backup-verify.service backup-baseline.service

# --- 3. Remove installed entry points only ---
# Remove links still pointing to this checkout and the known systemd files. The
# working tree, private TOML, SSH keys, current files and history are outside
# the removal list.
for name in start-backup stop-backup start-sync stop-sync backup-status backup-plan; do
    dst=/usr/local/bin/$name
    if [[ $(readlink "$dst") == "$base/scripts/$name" ]]; then sudo unlink "$dst"; fi
done
sudo rm -- "$dir"/backup{,-verify,-baseline,-audit}.service "$dir"/backup{,-audit}.timer
sudo systemctl daemon-reload
echo 'Removed services and commands. Checkout, settings, dependencies and backup data retained.'
