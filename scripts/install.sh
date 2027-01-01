#!/bin/bash
set -euo pipefail

# --- 1. Choose the installation account and checkout ---
# The service runs as the caller and the command links point back here. Running
# the whole installer as root would select the wrong home and SSH identity. Only
# machine-wide installation steps use sudo.
base=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$base"
user=$(id -un)
[[ $EUID != 0 ]] || { echo 'Run as the backup account with sudo access.' >&2; exit 1; }

# Seed a private template once and stop. A second installation must preserve any
# host-specific keys, mount choices and folder pairs already configured.
if [[ ! -f backup.toml ]]; then
    install -m600 backup.example.toml backup.toml
    echo 'Created backup.toml. Edit it and rerun this installer.'
    exit 1
fi

# --- 2. Check platform requirements ---
# The units read kernel events through the journal. Install missing transfer and
# mount tools on apt-based systems. Importing tomllib separately catches
# distributions whose default Python is too old.
command -v systemctl >/dev/null
getent group systemd-journal >/dev/null
if ! command -v rclone >/dev/null || ! command -v python3 >/dev/null || ! command -v findmnt >/dev/null; then
    command -v apt-get >/dev/null || { echo 'Install python3, rclone and util-linux first.'; exit 1; }
    sudo apt-get update
    sudo apt-get install -y python3 rclone util-linux
fi
python3 -c 'import tomllib' || { echo 'Python 3.11+ required'; exit 1; }
chmod 600 backup.toml

# --- 3. Reuse the application preflight ---
# The embedded Python reads the same settings as a job and tests local
# prerequisites without transferring files. Its stdout is a two-line protocol
# with Bash. Keep diagnostic output on stderr and reject unsupported path
# characters before template substitution.
config=$(PYTHONPATH=scripts python3 -c '
from settings import ROOTS, DEVICES, REMOTE
from backup import drive, pairs
from guard import sensors, devices
from pathlib import Path
import re

# Fail before any system-wide changes if a required device or sensor is
# unavailable. Opening the SSH files checks readability only. The preview will
# exercise authentication against the remote machine.
try:
    pairs()
    drive()
    devices()
    sensors(False)
except (RuntimeError,ValueError) as error:
    raise SystemExit(f"Invalid backup.toml: {error}") from None
for k in ("key","known_hosts"):
    with Path(REMOTE[k]).open("rb"): pass
mounts = [device["mount"] for device in DEVICES]
for p in (*ROOTS,*mounts):
    if not re.fullmatch(r"/[a-zA-Z0-9_./-]*",str(p)): raise SystemExit("Unsupported systemd path")
print(*mounts)
print(*ROOTS)')
mapfile -t paths <<< "$config"
[[ ${#paths[@]} == 2 ]]
mount=${paths[0]}
roots=${paths[1]}
read -ra destinations <<< "$roots"
[[ $base =~ ^/[a-zA-Z0-9_./-]+$ && $user =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ ]] || exit 1

# --- 4. Prepare the service definitions ---
# Do not replace the command links while an existing job is running. The output
# directory must already be usable before systemd can grant write access to it
# inside the service sandbox.
# Generic names may belong to another backup tool. Check the unit search
# path, including vendor units, before installing or disabling anything.
for unit in backup.service backup-baseline.service backup-verify.service backup-audit.service backup.timer backup-audit.timer; do
    existing=$(systemctl show -p FragmentPath --value "$unit")
    if [[ -n $existing ]]; then
        if [[ $existing != "/etc/systemd/system/$unit" ]] ||
           ! grep -Fxq "WorkingDirectory=$base" /etc/systemd/system/backup.service ||
           { [[ $unit == *.service ]] && ! grep -Fxq "WorkingDirectory=$base" "$existing"; } ||
           { [[ $unit == *.timer ]] && ! python3 scripts/schedule.py owned "$existing"; }; then
            echo "Refusing to replace unrelated or customized $unit" >&2
            exit 1
        fi
    fi
done

if systemctl is-active --quiet backup.timer backup-audit.timer backup-audit.service backup.service backup-baseline.service backup-verify.service; then
    echo 'Stop existing backup and sync jobs before installation.'
    exit 1
fi
for root in "${destinations[@]}"; do
    if [[ ! -d $root ]]; then mkdir -p -m 700 "$root"; fi
    [[ -w $root ]]
done

# Render all units into a temporary directory. Validate the set before copying
# any of them. The EXIT trap removes only generated files and their temporary
# directory.
stage=$(mktemp -d)
trap 'rm -f "$stage"/backup*.service "$stage"/backup*.timer; rmdir "$stage"' EXIT
python3 scripts/schedule.py render > "$stage/backup.timer"
python3 scripts/schedule.py render-audit > "$stage/backup-audit.timer"
for file in systemd/*.service; do
    sed -e "s|@BASE@|$base|g;s|@USER@|$user|g;s|@MOUNT@|$mount|g;s|@ROOT@|$roots|g" "$file" > "$stage/${file##*/}"
done
systemd-analyze verify "$stage"/*

# --- 5. Check command ownership ---
# A prior release installed standalone scripts. Accept those carrying the
# project identifier or links already targeting this checkout. Refuse unexpected
# command collisions before installing units.
for name in start-backup stop-backup start-sync stop-sync backup-status backup-plan; do
    dst=/usr/local/bin/$name
    if [[ -e $dst && $(readlink -f "$dst") != "$base/scripts/$name" ]]; then
        grep -q 'pi-backup' "$dst" || { echo "Refusing to replace $dst"; exit 1; }
    fi
done

# --- 6. Publish the validated installation ---
# Install the rendered units and link the commands directly to their
# tracked scripts. Retire the old automatic activation hook. Every installation
# ends with scheduling disabled so the operator controls the first sync.
sudo install -m644 "$stage"/* /etc/systemd/system/
for name in start-backup stop-backup start-sync stop-sync backup-status backup-plan; do
    sudo ln -sfnT "$base/scripts/$name" "/usr/local/bin/$name"
done
legacy=/etc/systemd/system/pi-backup-activate.service
if [[ -f $legacy ]] && grep -q 'Enable verified backup schedule' "$legacy"; then
    sudo rm -- "$legacy"
fi
sudo systemctl daemon-reload
sudo systemctl disable --now backup.timer backup-audit.timer
# Seed local sizes once. The viewer never walks large directory trees.
# The indexer has read-only access to the mirror and no Windows connection.
sudo systemd-run --quiet --wait --pipe --collect --unit=backup-status-index \
    --uid="$user" -p StateDirectory=linux-backup -p StateDirectoryMode=0700 \
    -p ProtectHome=read-only -p ProtectSystem=strict -p NoNewPrivileges=yes \
    /usr/bin/python3 "$base/scripts/status_index.py" ||
    echo 'Initial dashboard sizes unavailable. Workers will refresh them.' >&2
if [[ -x /usr/sbin/smartctl ]]; then
    bash scripts/install-smart.sh
fi
echo 'Installed. Backup scheduling disabled.'
