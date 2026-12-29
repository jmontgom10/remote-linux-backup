#!/usr/bin/python3
import fcntl, json, os, shutil, subprocess, sys, time, tomllib, re
from pathlib import Path
from datetime import datetime, timezone

MOUNT = Path('/mnt/nas-storage')
UUID = '68683945-aaf8-447a-a171-dbce970aa04a'
ROOT = MOUNT / 'backups/MONTGOMERY-DESK'
CONFIG = Path(__file__).with_name('backup.toml')

def pairs(config=CONFIG):
    data = tomllib.loads(config.read_text(encoding='utf-8-sig'))
    require(set(data)=={'pair'} and isinstance(data['pair'],list),'Expected [[pair]] entries')
    selected = []
    for p in data['pair']:
        require(set(p)=={'source','destination','enabled'} and type(p['enabled']) is bool,
                'Each pair needs source, destination and enabled')
        if not p['enabled']:
            continue
        src = p['source'].replace(chr(92),'/').rstrip('/')
        require(re.fullmatch(r'[A-Za-z]:/[^:*?"<>|]+',src) and
                all(x and x.rstrip(' .')==x for x in src.split('/')[1:]),'Use an absolute Windows folder')
        root = Path(p['destination'])
        require(root.resolve()==root and (root==ROOT or
                (root.is_relative_to(ROOT) and root.relative_to(ROOT).parts[0] not in
                 ('current','history') and all(not x.startswith('.') for x in root.relative_to(ROOT).parts))),
                f'Use a dedicated directory under {ROOT}')
        for other,_ in selected:
            require(not (root.is_relative_to(other) or other.is_relative_to(root)),
                    'Overlapping destinations')
        selected.append((root,'desk:/'+src))
    require(selected,'No enabled pairs')
    return selected

def ready(root,src):
    marker = root/'.verified'
    require(marker.is_file() and not marker.is_symlink() and marker.read_text()==src
            and (root/'current').is_dir(),f'Verify {root} first')

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def drive(mount=MOUNT, expected=UUID):
    actual = subprocess.check_output(['findmnt','-nro','UUID','--mountpoint',str(mount)],text=True)
    require(actual.strip() == expected, 'Wrong drive')

def rc(*args, capture=False):
    if args[0] in ('copy','sync') and str(args[1]).startswith('desk:/') and '--dry-run' not in args:
        from adaptive import transfer
        return transfer(['rclone','--config','/dev/null','--retries','1',
            '--low-level-retries','1','--transfers','1','--checkers','2',
            '--multi-thread-streams','0','--stats','1m','--stats-log-level','NOTICE',*args])
    return subprocess.run(['rclone','--config','/dev/null','--retries','1',
        '--transfers','2','--checkers','4','--stats','1m','--stats-log-level','NOTICE',
        *args], check=True, text=True, stdout=subprocess.PIPE if capture else None).stdout

def files(path):
    return {item['Path'] for item in json.loads(rc('lsjson','-R','--files-only',path,capture=True))}

def expire(history):
    for folder in history.iterdir():
        if folder.is_symlink() or not folder.is_dir():
            continue
        try:
            archived = datetime.strptime(folder.name,'%Y%m%dT%H%M%S.%fZ').replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if time.time() - max(archived.timestamp(),folder.stat().st_mtime) > 30*86400:
            shutil.rmtree(folder)

def run(root, src, mode):
    require(root.resolve() == root and root.is_dir(), 'Invalid destination')
    with (root/'.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current, history, verified = root/'current', root/'history', root/'.verified'
        require(not current.is_symlink() and not history.is_symlink(), 'Unsafe destination')
        if mode == 'sync':
            ready(root,src)
        else:
            verified.unlink(missing_ok=True)
        incoming = files(src)
        require(incoming, 'Empty source')
        current.mkdir(exist_ok=True)
        history.mkdir(exist_ok=True)
        existing = files(current)
        limit = min(100,max(1,len(existing)//20))
        missing = existing - incoming
        print(mode, len(incoming),'source files,',len(missing),'destination-only',flush=True)
        archive = history / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
        options = ['--backup-dir',archive,'--create-empty-src-dirs']
        if mode == 'sync':
            require(len(missing) <= limit, 'Deletion limit exceeded')
            rc('sync',src,current,*options,'--delete-after','--max-delete',str(limit))
            expire(history)
        else:
            if mode == 'copy':
                rc('copy',src,current,*options)
            else:
                rc('check',src,current,'--download')
                verified.write_text(src)
        print(mode,'completed',flush=True)

if __name__ == '__main__':
    os.umask(0o077)
    mode, = sys.argv[1:]
    require(mode in ('copy','verify','sync','ready','list','preview'),'Invalid mode')
    drive()
    os.chdir(ROOT)
    settings = dict(TYPE='sftp',HOST='montgomery-desk',USER='jordan',
        KEY_FILE='/home/jordan/.ssh/id_ed25519',KNOWN_HOSTS_FILE='/home/jordan/.ssh/known_hosts',
        DISABLE_HASHCHECK='true',SHELL_TYPE='none')
    os.environ.update({'RCLONE_CONFIG_DESK_'+k:v for k,v in settings.items()})
    selected = pairs()
    for root,src in selected:
        print(src,'->',root,flush=True)
        if mode in ('ready','sync'):
            ready(root,src)
    if mode in ('list','ready'):
        sys.exit(0)
    with (ROOT/'.run-lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        for root,src in selected:
            if mode=='copy':
                root.mkdir(parents=True,exist_ok=True)
            print('Processing',root,flush=True)
            if mode=='preview':
                rc('copy',src,root/'current','--dry-run','--create-empty-src-dirs')
            else:
                run(root,src,mode)


