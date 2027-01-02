"""Read-only plans. Later experiments must name the settings they inherit."""
import json
from pathlib import Path
import shutil
from .dataset import SOURCE, inventory

MOUNT = Path('/mnt/storage-hdd01')
DESTINATION = MOUNT / 'backups/MONTGOMERY-DESK/test-backup-data/benchmark'
HOLD = Path('/var/lib/linux-backup/sync-hold')
RESULTS = Path.home() / 'benchmark-results'
DEFAULT = dict(hash_workers=1, transfer_workers=1, verification_workers=1,
               staging_files=4, staging_mib=512, max_transfer_mib_s=8, io_policy='auto')
CHANGES = {
    'B01': dict(staging_files=1, io_policy='sequential'),
    'B02': {},
    'B03': dict(io_policy='concurrent'),
    'B04': dict(io_policy='concurrent', transfer_workers=2),
    'B05': dict(io_policy='concurrent', transfer_workers=2, verification_workers=2),
    'B06': dict(hash_workers=2),
    'B07': dict(hash_workers=4),
    'B08': dict(staging_files=2, staging_mib=128),
    'B09': dict(staging_files=8, staging_mib=1024),
    'B10': dict(max_transfer_mib_s=4),
    'B11': dict(max_transfer_mib_s=6),
}


def profile(name, winners=()):
    """Carry each selected winner forward, including an unchanged incumbent."""
    selected = DEFAULT.copy()
    prior = 0
    for step in (*winners, name):
        if step not in CHANGES:
            raise ValueError('Unknown benchmark profile')
        number = int(step[1:])
        if number <= prior or (prior and number <= 5):
            raise ValueError('Specify one baseline followed by increasing experiment groups')
        if number >= 6:
            group = (number - 6) // 2
            if not prior or (prior > 5 and (prior - 6) // 2 >= group):
                raise ValueError('Supply earlier winners with --base B02 or e.g. --base B04,B06')
        selected.update(CHANGES[step])
        prior = number
    return selected


def plan(name, winners=()):
    """Return the complete prospective workload without reading live settings."""
    sizes = inventory()
    return dict(profile=name, base=list(winners), settings=profile(name, winners),
                source=SOURCE, destination=str(DESTINATION / name), files=len(sizes),
                bytes=sum(sizes.values()), thermal_control=True, execution_enabled=False,
                steps=['validate source and manifest', 'require fresh isolated catalog',
                       'measure guarded initial copy', 'check all committed digests', 'save report'])


def preflight(proposal):
    """Local readiness checks only. Never touch the source or grant authorization."""
    reasons = ['Preview only. B01 needs separate authorization, deadline and manifest.']
    try:
        HOLD.lstat()
    except FileNotFoundError:
        pass
    else:
        reasons.append('Safety hold active')
    target = Path(proposal['destination'])
    if not MOUNT.is_mount() or MOUNT.resolve() != MOUNT:
        reasons.append('Expected direct HDD mount unavailable')
    elif target.resolve() != target or any(p.is_symlink() or (p.exists() and not p.is_dir())
                                            for p in target.parents):
        reasons.append('Redirected or invalid destination')
    elif target.exists() or target.is_symlink():
        reasons.append('Destination already occupied')
    elif shutil.disk_usage(MOUNT).free < proposal['bytes']:
        reasons.append('Insufficient space even before reserve')
    return reasons


def toml(settings):
    """Serialize only benchmark knobs. Private remote account fields stay out."""
    return ''.join(f'{key} = {json.dumps(settings[key])}\n' for key in DEFAULT)
