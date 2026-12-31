from pathlib import Path
import tomllib
import subprocess

# --- 1. Locate this installation ---
# Every process imports this module independently. Find the checkout from the
# module's real location so commands invoked through a symlink read the same
# private file as the services. Accept a UTF-8 byte order mark from Windows.
BASE = Path(__file__).resolve().parents[1]
CONFIG = BASE / 'backup.toml'
if not CONFIG.is_file():
    raise SystemExit('Copy backup.example.toml to backup.toml and configure this host first.')
# Report the private file and the parser's location at every entry point.
# Guessing which duplicate section wins could change the backup policy.
try:
    DATA = tomllib.loads(CONFIG.read_text(encoding='utf-8-sig'))
except tomllib.TOMLDecodeError as error:
    raise SystemExit(f'Invalid TOML in {CONFIG}: {error}') from None
PLAN = None
if 'schema_version' in DATA:
    from storage_plan import parse
    try:
        PLAN = parse(DATA)
        DATA = PLAN.data
    except (ValueError,OSError,RuntimeError,subprocess.SubprocessError) as error:
        raise SystemExit(f'Invalid configuration in {CONFIG}: {error}') from None
elif isinstance(DATA.get('storage'),list):
    raise SystemExit('Add schema_version = 2 before the first table when using [[storage]].')
elif set(DATA) - {'schedule','integrity','deletion','dashboard'} != {'remote','storage','monitor','pair'}:
    raise SystemExit('Expected [remote], [storage], [monitor], optional [schedule], [dashboard], [deletion] and [integrity], and [[pair]]')


def deletion_policy(data):
    """Validate deletion limits or supply the compatibility defaults."""
    # Require the entire budget when supplied so a typo cannot widen it.
    policy = data.get('deletion', dict(percent=5, minimum=1, maximum=100))
    if (not isinstance(policy, dict) or set(policy) != {'percent','minimum','maximum'}
            or any(type(v) is not int for v in policy.values())
            or not 0 <= policy['percent'] <= 100
            or not 0 <= policy['minimum'] <= policy['maximum'] <= 2**63-1):
        raise SystemExit('Invalid [deletion]: use integer percent (0-100), minimum and maximum (0 <= minimum <= maximum)')
    return policy


DELETION = deletion_policy(DATA)


def integrity_calendar(data):
    """Return the independent audit calendar or enable checks on every sync."""
    # Preserve full comparisons on older installations. A typo must not
    # silently switch off either the old checks or the scheduled audit.
    policy = data.get('integrity', {'mode':'every_sync'})
    if data.get('schema_version')==2:
        return policy.get('full_check_calendar')
    if isinstance(policy, dict):
        if policy == {'mode':'every_sync'}:
            return None
        if set(policy) == {'mode','full_check_calendar'} and policy['mode'] == 'periodic':
            value = policy['full_check_calendar']
            if isinstance(value,str) and value.strip():
                return value
    raise SystemExit('Use [integrity] mode="every_sync" or mode="periodic" with full_check_calendar')


CHECK_CALENDAR = integrity_calendar(DATA)

# --- 2. Map configuration sections to consumers ---
# The backup engine checks the primary filesystem before writing. The guard
# watches that filesystem plus all optional devices, even when a pair does not
# target those additional disks.
REMOTE = DATA['remote']
STORAGES = PLAN.storage if PLAN else [DATA['storage']]
# The first active root anchors the global lock, never all pair paths.
# A disabled-only review has no enrolled devices or writable roots.
STORAGE = (STORAGES or DATA['storage'])[0]
ROOTS = [Path(s['root']) for s in STORAGES]
MOUNT = Path(STORAGE['mount'])
UUID = STORAGE['uuid']
ROOT = Path(STORAGE['root'])
PI = DATA['monitor']['raspberry_pi']
DEVICES = [*STORAGES, *DATA['monitor'].get('extra',[])]
RETENTION = DATA['retention']['days'] if PLAN else 30


def owner(root):
    """Resolve the device for a validated pair directory, retaining legacy paths."""
    return PLAN.owners[root] if PLAN else STORAGE

# --- 3. Reject unsafe roots and ambiguous flags ---
# Require a real TOML boolean and keep writes inside a dedicated directory below
# the mount. Resolving the root also detects paths redirected by existing
# symlinks.
if type(PI) is not bool or not UUID or not REMOTE['user'] or not REMOTE['host']:
    raise SystemExit('Invalid monitor, storage or remote configuration')
if not (MOUNT.is_absolute() and ROOT.resolve()==ROOT and ROOT!=MOUNT and ROOT.is_relative_to(MOUNT)):
    raise SystemExit('Use a dedicated absolute storage root below the mount')

# Expand the account's home before passing paths to rclone. No shell is involved
# in the subprocess call, so a literal tilde would otherwise be unreliable.
for name in ('key','known_hosts'):
    REMOTE[name] = str(Path(REMOTE[name]).expanduser().resolve())
