from pathlib import Path
import tomllib

BASE = Path(__file__).resolve().parents[1]
CONFIG = BASE / 'backup.toml'
if not CONFIG.is_file():
    raise SystemExit('Copy backup.example.toml to backup.toml and configure this host first.')
DATA = tomllib.loads(CONFIG.read_text(encoding='utf-8-sig'))
if set(DATA) != {'remote','storage','monitor','pair'}:
    raise SystemExit('Expected [remote], [storage], [monitor] and [[pair]]')
REMOTE = DATA['remote']
STORAGE = DATA['storage']
MOUNT = Path(STORAGE['mount'])
UUID = STORAGE['uuid']
ROOT = Path(STORAGE['root'])
PI = DATA['monitor']['raspberry_pi']
DEVICES = [STORAGE, *DATA['monitor'].get('extra',[])]
if type(PI) is not bool or not UUID or not REMOTE['user'] or not REMOTE['host']:
    raise SystemExit('Invalid monitor, storage or remote configuration')
if not (MOUNT.is_absolute() and ROOT.resolve()==ROOT and ROOT!=MOUNT and ROOT.is_relative_to(MOUNT)):
    raise SystemExit('Use a dedicated absolute storage root below the mount')
for name in ('key','known_hosts'):
    REMOTE[name] = str(Path(REMOTE[name]).expanduser().resolve())
