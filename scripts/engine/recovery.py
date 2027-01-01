"""Serial primary publication and file-level recovery for Stages 5C and 5D.

The caller supplies a pre-enrolled binding, a complete source scanner,
a Phase 4 provider and a streaming transport. There is no service entry
point here. A read-only preview is never accepted as permission to write.
"""
from dataclasses import asdict
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
import time
from pathlib import Path

from catalog import connect, generations, operations, uid
from catalog.connection import require
from hardware import sensors
from integrity import Reference, Stamp
from integrity.verification import identity, reader
from storage_checks import capacity, preflight
from .inventory import local, unique
from .planner import plan
from .preview import HOLD, snapshot
from .publication import publish
from .relocation import relocate
from .staging import Store


def mount_identity(root):
    """Check the live mount instance as well as the device and pair directory inode."""
    fd = os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        info = Path(f'/proc/self/fdinfo/{fd}').read_text().splitlines()
        mount = next(line for line in info if line.startswith('mnt_id:'))
        return mount,os.fstat(fd).st_dev,os.fstat(fd).st_ino
    finally:
        os.close(fd)


@contextmanager
def locked(root):
    """Take a nonblocking directory lock without creating lock files."""
    fd = os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def fingerprint(value):
    """Bind replay to the exact policy and inventory, independent of listing order."""
    return sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).digest()


class Job:
    """Single coordinator under the pair lock. No automatic retry of failed jobs."""

    def __init__(self, config, spec, binding, scan, provider, transfer, event=lambda point:None):
        self.config,self.spec,self.binding = config,spec,binding
        self.scan,self.provider,self.transfer,self.event = scan,provider,transfer,event
        self.root = Path(spec['destination'])
        self.device = config.owners[self.root]
        self.pi = config.data['monitor']['raspberry_pi']
        self.sample_at = 0
        self.policy = fingerprint(config.data)
        self.mounted = mount_identity(self.root)
        self.store = Store(self.root,reader(self.pi),self.guard,event)

    def guard(self):
        """Fail closed even on a dangling hold link. Never modify a safety hold."""
        try:
            HOLD.lstat()
        except FileNotFoundError:
            pass
        else:
            require(False,'Safety hold active')
        require(self.root.resolve()==self.root and mount_identity(self.root)==self.mounted,
                'Storage changed during publication')
        # Block writes on every hold or remount check, but avoid starting
        # vcgencmd for every 256 KiB block of a large file.
        if self.pi and time.monotonic()>=self.sample_at:
            sensors(False)
            self.sample_at = time.monotonic()+3

    def space(self, size):
        """Recheck free space for the current file in addition to the whole plan."""
        capacity(self.device,size)

    def stable(self, name, data):
        """Recheck the full source identity at each individual publish boundary."""
        self.guard()
        stamp = Stamp(**data['stamp'])
        require(self.provider.query({name:stamp.size}).get(name)==stamp,'Source changed: '+name)

    def inventory(self):
        """Never infer missing files from a failed or incomplete source scan."""
        incoming,folders = self.scan()
        require(incoming and all(isinstance(s,Stamp) for s in incoming.values()),
                'Unstable or empty inventory')
        unique([*incoming,*folders])
        return incoming,fingerprint([{n:asdict(s) for n,s in incoming.items()},sorted(folders)])

    def prepare(self, incoming, inventory):
        """Replan under lock. Resolve every candidate digest before recording intent."""
        files,dirs,old,token = snapshot(self.spec,self.config)
        cached = {}
        def query(sizes):
            """Share one source hash between move classification and staging."""
            cached.update(self.provider.query(sizes,hashing=True))
            return {n:cached[n] for n in sizes}

        def confirm(name,stamp):
            """Verify local candidates independently using the Pi duty budget."""
            self.store.check(self.store.path('current/'+name),old[name].digest,stamp[2],stamp)
            return old[name].digest

        proposal = plan(incoming,files,old,self.config.data,query,confirm,local_dirs=dirs)
        require(not proposal.blockers,'Blocked plan: '+str(proposal.blockers[:3]))
        actions = [a for a in proposal.actions if a.kind!='UNCHANGED']
        require(not any(a.kind=='DELETED' for a in actions),'Deletion requires Phase 7')
        require(token,'Explicit enrollment required')
        if not actions:
            return None
        self.space(proposal.additional)
        needed = {a.name:a.size for a in actions if a.name not in cached}
        if needed:
            query(needed)
        require(self.inventory()[1]==inventory,'Source changed during planning')
        require(snapshot(self.spec,self.config)[0]==files,'Local inventory changed')
        generation = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-')+uid()
        cycles = {n:group[0] for group in proposal.cycles for n in group}
        existing = {r['relative_path']:r for r in self.db.execute(
            "SELECT * FROM paths WHERE location='current'")}

        def journal():
            """One transaction for generation and intent. No network calls here."""
            for a in actions:
                ref = cached[a.name]
                require(isinstance(ref,Reference) and ref.stamp==incoming[a.name]
                        and ref.provenance in ('SOURCE_WINDOWS','SOURCE_POWERSHELL','SOURCE_SFTP'),
                        'Missing stable reference')
                kind = {'MOVED':'move','METADATA_ONLY':'verify'}.get(a.kind,'copy')
                key = a.origin if kind=='move' else a.name
                previous = existing.get(key)
                if kind!='copy':
                    require(ref.digest==old[key].digest,'Inconsistent source reference')
                op = uid()
                data = dict(action=a.kind,stamp=asdict(ref.stamp),method=ref.provenance,
                            local=files.get(key),path_id=previous['path_id'] if previous else None,
                            old_digest=old[key].digest.hex() if previous else None,
                            days=self.config.data['retention']['days'],cycle=cycles.get(a.name),
                            reuse_stamp=files.get(a.origin),check='sync' if token[2] else 'baseline')
                operations.intent(self.db,generation,op,kind,data,source=a.origin or a.name,
                                  target=a.name,staging='.backup/staging/'+op,
                                  old=previous['version_id'] if previous else None,
                                  new=uid() if kind=='copy' else previous['version_id'],expected=ref.digest)

        self.guard()
        generations.begin(self.db,generation,'sync' if token[2] else 'baseline',
                          self.policy,inventory,False,journal)
        self.event('intent')
        return generation

    def execute(self, generation):
        """Group only dependent swaps. Completed work is never redownloaded."""
        groups = {}
        for row in operations.unfinished(self.db):
            op = row['operation_id']
            require(row['generation_id']==generation and row['kind'] in ('move','copy','verify')
                    and row['staging_path']=='.backup/staging/'+op
                    and len(op)==32 and all(c in '0123456789abcdef' for c in op),
                    'Unrecognized pending operation')
            cycle = json.loads(row['source_identity'])['cycle']
            groups.setdefault((bool(cycle),cycle or op),[]).append(row)
        for group in groups.values():
            self.guard()
            if group[0]['kind']=='move':
                relocate(self,group)
            else:
                publish(self,group[0])

    def reconcile(self, incoming, generation, resuming=False):
        """Check previously completed files by their verified post-rename identities.

        A crash after a per-file transaction leaves the old head pointer in
        place. Never commit the new head until all published paths reconcile.
        """
        # Check all completed work before attempting any further publication.
        # In-flight names may be between two durable locations. The specific
        # operation must prove their layout before it can advance.
        busy = set()
        if resuming:
            for row in operations.unfinished(self.db):
                busy.add(row['target_path'])
                if row['kind']=='move':
                    busy.add(row['source_path'])
        current,_ = local(self.root/'current')
        require(current.keys()-busy==incoming.keys()-busy,'Unexpected final path set')
        rows = self.db.execute("""SELECT p.*,o.device_id,o.inode,o.size_bytes,o.mtime_ns,o.ctime_ns
            FROM paths p JOIN observations o ON o.rowid=(
                SELECT max(rowid) FROM observations WHERE path_id=p.path_id
                AND mapping_generation=p.generation_id AND outcome='match')
            WHERE p.location='current' OR p.archive_generation=?""",(generation,))
        names = set()
        for row in rows:
            name = row['relative_path']
            stamp = tuple(row[k] for k in ('device_id','inode','size_bytes','mtime_ns','ctime_ns'))
            if row['location']=='current':
                if name in busy:
                    continue
                expected = Stamp(stamp[2],row['source_modified_ns'],row['source_created_ns'],
                                 row['source_changed_ns'],row['source_identity'])
                require(current.get(name)==stamp and incoming.get(name)==expected,
                        'Stale completed path '+name)
                names.add(name)
            else:
                path = self.store.path('history/'+generation+'/'+name)
                require(identity(path)==stamp,'Archived version changed')
        require(names==incoming.keys()-busy,'Incomplete committed paths')
        if resuming:
            return
        for row in self.db.execute("SELECT operation_id,staging_path FROM operations WHERE generation_id=?",
                                   (generation,)):
            require(row['staging_path']=='.backup/staging/'+row['operation_id']
                    and len(row['operation_id'])==32 and all(c in '0123456789abcdef'
                    for c in row['operation_id']),'Invalid slot')
            self.store.tidy(row['staging_path'])

    def run(self):
        """Serialize writers on the first active storage root, then the pair."""
        self.guard()
        remote = self.config.data['remote']
        require(self.spec in self.config.data['pair'] and self.spec['enabled']
                and 'redundant' not in self.spec and self.binding.role=='primary'
                and self.binding.pair_name==self.spec['name']
                and self.binding.source_root==self.spec['source']
                and self.binding.source_host==remote['host'] and self.binding.source_user==remote['user']
                and self.binding.storage_name==self.device['name']
                and self.binding.storage_uuid==self.device['uuid']
                and self.binding.pair_root==str(self.root),'Invalid primary binding')
        require(fingerprint(self.config.data)==self.policy,'Configuration changed')
        mounts = preflight(self.config)
        with locked(self.config.storage[0]['root']), locked(self.root):
            self.guard()
            with connect(self.binding) as self.db:
                incoming,inventory = self.inventory()
                pending = self.db.execute("SELECT * FROM generations WHERE state='pending'").fetchone()
                if pending:
                    require(pending['config_digest']==self.policy and pending['inventory_digest']==inventory
                            and not pending['replica_required'],'Recovery plan changed')
                    require(not self.db.execute('SELECT 1 FROM incidents WHERE resolved_at IS NULL').fetchone(),
                            'Unresolved integrity incident')
                    generation = pending['generation_id']
                    generations.verified(self.db)
                    self.reconcile(incoming,generation,resuming=True)
                else:
                    generation = self.prepare(incoming,inventory)
                    if not generation:
                        return None
                self.execute(generation)
                self.event('before_generation')
                require(self.inventory()[1]==inventory,'Inventory changed before commit')
                self.reconcile(incoming,generation)
                self.guard()
                require(preflight(self.config)==mounts,'Storage changed before commit')
                with generations.publish(self.db,generation):
                    pass
                return generation
