#!/bin/bash
set -euo pipefail

# SMART has an independent lifecycle. This installer never starts, stops or
# reschedules the mirror. It may also be run alone after adding smartmontools.
base=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$base"
[[ $EUID != 0 && $base =~ ^/[a-zA-Z0-9_./-]+$ ]] || exit 1
lib=/usr/local/lib/linux-backup-smart
units=/etc/systemd/system
owner="# linux-backup-smart owner $base"
for unit in backup-smart.service backup-smart.timer; do
    existing=$(systemctl show -p FragmentPath --value "$unit")
    if [[ -n $existing || -e $units/$unit || -L $units/$unit ]]; then
        [[ $existing == "$units/$unit" && ! -L $units/$unit ]] && grep -Fxq "$owner" "$units/$unit" ||
            { echo "Refusing unrelated $unit" >&2; exit 1; }
    fi
done
if [[ -e $lib || -L $lib ]]; then
    [[ ! -L $lib ]] && grep -Fxq "$owner" "$lib/owner" ||
        { echo "Refusing unrelated $lib" >&2; exit 1; }
fi

if [[ ${1:-} == --remove ]]; then
    if [[ -f $units/backup-smart.timer ]]; then
        sudo systemctl disable --now backup-smart.timer
        sudo systemctl stop backup-smart.service
        sudo rm -f -- "$units"/backup-smart.{timer,service}
        sudo systemctl daemon-reload
    fi
    if [[ -d $lib ]]; then
        sudo rm -f -- "$lib"/{collector.py,devices.json,owner}
        sudo rmdir "$lib"
    fi
    exit 0
fi

[[ $# == 0 && -x /usr/sbin/smartctl ]] || { echo 'Install smartmontools first.' >&2; exit 1; }
stage=$(mktemp -d)
trap 'rm -f "$stage"/{owner,devices.json,backup-smart.service,backup-smart.timer}; rmdir "$stage"' EXIT
# Parse the private file as the invoking user. The isolated service never
# imports from the writable checkout or receives credentials or commands.
PYTHONPATH=scripts python3 -c '
import json
from settings import DEVICES
print(json.dumps({d["mount"]:d["uuid"] for d in DEVICES}))' > "$stage/devices.json"
echo "$owner" > "$stage/owner"
for unit in backup-smart.service backup-smart.timer; do
    sed -e "s|@BASE@|$base|g;s|@GID@|$(id -g)|g" "systemd/smart/$unit" > "$stage/$unit"
done
systemd-analyze verify "$stage"/backup-smart.*
sudo install -d -o root -g root -m755 "$lib"
sudo install -m644 "$stage/owner" "$lib/owner"
sudo install -m600 "$stage/devices.json" "$lib/devices.json"
sudo install -m644 scripts/smart_collector.py "$lib/collector.py"
sudo install -m644 "$stage"/backup-smart.* "$units/"
sudo systemctl daemon-reload
sudo systemctl enable --now backup-smart.timer
sudo systemctl start backup-smart.service
echo 'SMART monitoring enabled. Backup schedules unchanged.'
