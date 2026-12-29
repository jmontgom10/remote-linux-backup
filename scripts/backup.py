#!/usr/bin/python3
import fcntl, json, os, shutil, subprocess, sys, time
from pathlib import Path
from datetime import datetime, timezone

MOUNT = Path('/mnt/nas-storage')
UUID = '68683945-aaf8-447a-a171-dbce970aa04a'
ROOT = MOUNT / 'backups/MONTGOMERY-DESK'
SOURCE = 'desk:/D:/pi-nas-sync'

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def drive(mount=MOUNT, expected=UUID):
    actual = subprocess.check_output(['findmnt','-nro','UUID','--mountpoint',str(mount)],text=True)
    require(actual.strip() == expected, 'Wrong drive')

def rc(*args, capture=False):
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
            require(verified.is_file() and current.is_dir(), 'Baseline not verified')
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
                verified.touch()
        print(mode,'completed',flush=True)

if __name__ == '__main__':
    os.umask(0o077)
    mode, = sys.argv[1:]
    require(mode in ('copy','verify','sync'),'Choose copy, verify or sync')
    drive()
    os.chdir(ROOT)
    settings = dict(TYPE='sftp',HOST='montgomery-desk',USER='jordan',
        KEY_FILE='/home/jordan/.ssh/id_ed25519',KNOWN_HOSTS_FILE='/home/jordan/.ssh/known_hosts',
        DISABLE_HASHCHECK='true',SHELL_TYPE='none')
    os.environ.update({'RCLONE_CONFIG_DESK_'+k:v for k,v in settings.items()})
    run(ROOT,SOURCE,mode)
