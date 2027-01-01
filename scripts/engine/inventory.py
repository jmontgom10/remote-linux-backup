"""Complete Windows, Linux and committed catalog snapshots for a single pair."""
import json
import os
from pathlib import Path
import stat
import subprocess

from catalog import Binding, connect, generations, records
from integrity import Changed, Stamp, Windows
from integrity.models import relative
from integrity.sftp import timestamp
from integrity.verification import identity
from storage_plan import require
from .models import Accepted


def unique(entries):
    """Reject Windows aliases on either side, including case-only directory collisions."""
    seen = set()
    for name in entries:
        key = records.relative(relative(name))
        require(key not in seen,f'Duplicate normalized path {name!r}')
        seen.add(key)


def local(current):
    """Enumerate without following symlinks. Never treat an unreadable tree as empty."""
    files,dirs = {},set()
    if not current.exists():
        require(not current.is_symlink(),'Dangling current link')
        return files,dirs
    require(current.is_dir() and current.resolve()==current,'Invalid current directory')
    stack = [current]
    while stack:
        parent = stack.pop()
        for item in parent.iterdir():
            name = item.relative_to(current).as_posix()
            info = item.lstat()
            if stat.S_ISDIR(info.st_mode):
                dirs.add(name)
                stack.append(item)
            else:
                require(stat.S_ISREG(info.st_mode) and info.st_nlink==1,
                        f'Unexpected link or special file {name!r}')
                files[name] = identity(item)
    unique([*files,*dirs])
    return files,dirs


def catalog_rows(root, spec, remote, device, role='primary'):
    """Read one consistent SQLite view. A missing catalog is valid only on a fresh root."""
    path = root/'.backup'/'integrity.sqlite3'
    if not path.exists():
        require(not root.exists() or not any(root.iterdir()),f'Unrecognized populated pair {root}')
        return {},None
    require(not any(path.with_name(path.name+s).exists() for s in ('-journal','-wal','-shm')),
            'Catalog busy or pending recovery')
    # Read-only discovery checks all configured identity fields. The catalog
    # supplies its generated pair ID, shared by peers and stable across scans.
    binding = Binding(spec['name'],spec['name'],role,remote['host'],remote['user'],
                      spec['source'],device['name'],device['uuid'],str(root))
    with connect(binding,readonly=True,discover=True) as db:
        db.execute('BEGIN')
        generations.clear(db)
        head = generations.head(db)
        meta = db.execute('SELECT * FROM catalog').fetchone()
        token = (meta['pair_id'],meta['catalog_id'],meta['committed_generation'])
        if head is None:
            require(not db.execute('SELECT 1 FROM generations').fetchone(),'Uncommitted catalog')
            return {},token
        require(head['primary_ack'] and head['replica_required']==('redundant' in spec)
                and (not head['replica_required'] or head['redundant_ack'])
                and head['manifest_digest']==generations.manifest(db),'Incomplete or divergent generation')
        rows = {}
        for row in db.execute("""SELECT p.*,v.size_bytes,v.sha256,o.device_id,o.inode,
                o.mtime_ns,o.ctime_ns,o.observed_sha256,o.size_bytes AS measured
                FROM paths p JOIN versions v USING(version_id)
                JOIN observations o ON o.rowid=(SELECT max(rowid) FROM observations
                  WHERE path_id=p.path_id AND mapping_generation=p.generation_id)
                WHERE location='current'"""):
            name = row['relative_path']
            size = row['size_bytes']
            require(row['path_key']==records.relative(relative(name)) and row['measured']==size
                    and row['observed_sha256']==row['sha256'],'Conflicting catalog evidence')
            stamp = None
            if row['source_modified_ns'] is not None:
                stamp = Stamp(size,row['source_modified_ns'],row['source_created_ns'],
                              row['source_changed_ns'],row['source_identity'])
            rows[name] = Accepted(stamp,(row['device_id'],row['inode'],size,
                                        row['mtime_ns'],row['ctime_ns']),row['sha256'])
        return rows,token+(head['manifest_digest'],)


class Source:
    """Use SFTP only for listings. The planner never downloads a file to hash it."""
    def __init__(self, data, spec):
        remote = data['remote']
        policy = data['integrity']
        root = spec['source'].replace('\\','/').rstrip('/')
        self.root = 'desk:/'+root
        self.worker = None if policy['source_hash_method']=='sftp' else Windows(remote,root,policy)
        options = dict(TYPE='sftp',HOST=remote['host'],USER=remote['user'],
                       KEY_FILE=str(Path(remote['key']).expanduser()),
                       KNOWN_HOSTS_FILE=str(Path(remote['known_hosts']).expanduser()),
                       DISABLE_HASHCHECK='true',SHELL_TYPE='none')
        self.env = {k:v for k,v in os.environ.items() if not k.startswith('RCLONE_')}
        self.env.update({'RCLONE_CONFIG_DESK_'+k:v for k,v in options.items()})

    def scan(self):
        """Fail closed on listing errors, ambiguous names and incomplete metadata."""
        listing = subprocess.run(['rclone','--config','/dev/null','--retries','1','lsjson',
                                  '-R',self.root],env=self.env,capture_output=True,
                                 check=True,timeout=600)
        rows = json.loads(listing.stdout)
        require(isinstance(rows,list) and rows,'Empty or invalid Windows inventory')
        unique(r['Path'] for r in rows)
        files,dirs = {},set()
        for row in rows:
            name = row['Path']
            require(type(row['IsDir']) is bool,'Invalid entry type')
            if row['IsDir']:
                dirs.add(name)
                continue
            size = row['Size']
            require(type(size) is int and size>=0,'Invalid inventory size')
            files[name] = Stamp(size,timestamp(row['ModTime']))
        require(files,'No readable source files')
        if self.worker:
            details = self.worker.query({n:s.size for n,s in files.items()})
            require(details.keys()==files.keys(),'Incomplete source metadata')
            for name,stamp in details.items():
                if isinstance(stamp,Changed) or stamp.size!=files[name].size:
                    files[name] = None
                else:
                    files[name] = stamp
        return files,dirs
