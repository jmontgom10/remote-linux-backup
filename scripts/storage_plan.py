"""Schema 2 parsing and target resolution. Importing this file never loads backup.toml."""
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess


def require(condition, message):
    """Stop at the first ambiguous setting before publishing a partial plan."""
    if not condition:
        raise ValueError(message)


def text(value):
    """Reject blank strings, terminal control characters and embedded line breaks."""
    return isinstance(value,str) and value.strip() and value.isprintable()


def table(value, label, required, optional=()):
    """Validate exact field names without echoing credential values."""
    require(isinstance(value,dict),f'{label}: expected table')
    missing = set(required)-value.keys()
    unknown = value.keys()-set(required)-set(optional)
    require(not missing,f'{label}: missing {sorted(missing)}')
    require(not unknown,f'{label}: unknown fields {sorted(unknown)}')


def directory(raw, label, simple=False):
    """Check literal spelling before pathlib can normalize ambiguous components."""
    require(text(raw) and raw.startswith('/') and not raw.startswith('//')
            and raw!='/' and str(Path(raw))==raw and '..' not in Path(raw).parts
            and '\\' not in raw and ':' not in raw, f'{label}: expected canonical absolute Linux directory')
    if simple:
        require(re.fullmatch(r'/[A-Za-z0-9_./-]+',raw),f'{label}: unsupported systemd path')
    path = Path(raw)
    require(path.resolve()==path and all(not part.exists() or part.is_dir()
                                         for part in (path,*path.parents)),
            f'{label}: symlink or non-directory in {path}')
    return path


def distinct(path, seen, label):
    """Compare path components so that photos and photos-old remain independent."""
    for previous in seen:
        require(not path.is_relative_to(previous) and not previous.is_relative_to(path),
                f'{label}: overlapping directories {previous} and {path}')
    seen.add(path)


def windows_path(raw):
    """Return the canonical SFTP spelling of a drive-qualified Windows folder."""
    require(text(raw), 'pair.source: expected Windows folder')
    src = raw.replace('\\','/').rstrip('/')
    require(re.fullmatch(r'[A-Za-z]:/[^:*?"<>|]+',src) and
            all(x and x.rstrip(' .')==x for x in src.split('/')[1:]),
            'pair.source: use an absolute Windows folder without traversal')
    return 'desk:/'+src


def calendar(value, label):
    """Validate one safe literal directive with the server's own calendar parser."""
    require(text(value) and re.fullmatch(r'[A-Za-z0-9 :*,./_+~-]+',value),
            f'{label}: expected a single calendar expression')
    result = subprocess.run(['systemd-analyze','calendar','--',value],
                            capture_output=True,timeout=10)
    require(result.returncode==0,f'{label}: invalid systemd calendar')


DEFAULTS = {
    'schedule':dict(on_calendar='*-*-* *:00,30:00'),
    'integrity':dict(mode='incremental',algorithm='sha256'),
    'scrub':dict(enabled=True,on_calendar='*-*-* 02:00:00',target_coverage_days=30,
                 maximum_duration_minutes=90,include_history=True),
    'pipeline':dict(transfer_workers=1,verification_workers=1,staging_files=4,
                    staging_mib=512,reuse_local_content=True,max_transfer_mib_s=8),
    'thermal':dict(target_c=67,cooldown_c=73,resume_c=70,resume_seconds=60,
                   maximum_cooldown_minutes=15),
    'retention':dict(days=30),
    'deletion':dict(percent=5,minimum=1,maximum=100),
    'redundancy':dict(failure_policy='strict'),
    'recovery':dict(automatic_repair=False,quarantine_corrupt_files=True),
    'monitor':dict(raspberry_pi=False,extra=[]),
    'dashboard':dict(storage_percent=[80,90,95],hdd_warning_c=50,ssd_warning_c=65),
}


def policies(data):
    """Apply documented defaults and validate even policies reserved for later phases."""
    for name,defaults in DEFAULTS.items():
        section = data.setdefault(name,{})
        optional = set(defaults)
        if name=='integrity':
            optional.update(('full_check_calendar','source_hash_method','windows_helper',
                             'hash_workers','source_change_retries','source_change_delay_seconds'))
        table(section,name,(),optional)
        for key,default in defaults.items():
            value = section.setdefault(key,deepcopy(default))
            require(type(value) is type(default),f'{name}.{key}: wrong type')
            if isinstance(default,str) and key!='on_calendar':
                require(value==default,f'{name}.{key}: expected {default}')
            if type(default) is int and name!='deletion':
                require(0<value<= (100 if name=='dashboard' else 2**63-1),
                        f'{name}.{key}: out of range')
    for key,low,high in [('transfer_workers',1,4),('verification_workers',1,2),
                         ('max_transfer_mib_s',1,8),('staging_files',1,32),('staging_mib',64,8192)]:
        require(low<=data['pipeline'][key]<=high,f'pipeline.{key}: out of range')
    thermal = data['thermal']
    require(10<=thermal['target_c']<=68,'Expected thermal.target_c in 10..68')
    require(thermal['target_c']<thermal['resume_c']<thermal['cooldown_c']<75,
            'Expected thermal.target_c < resume_c < cooldown_c < 75')
    require(thermal['resume_seconds']<60*thermal['maximum_cooldown_minutes'],
            'Resume interval must fit within cooldown timeout')
    for section in ('schedule','scrub'):
        calendar(data[section]['on_calendar'],section+'.on_calendar')
    if 'full_check_calendar' in data['integrity']:
        calendar(data['integrity']['full_check_calendar'],'integrity.full_check_calendar')
    integrity = data['integrity']
    moves = data['remote']['track_moves']
    method = integrity.setdefault('source_hash_method','powershell' if moves else 'sftp')
    require(method in ('windows','powershell','sftp'),'Unknown integrity.source_hash_method')
    require(method!='sftp' or not moves,'SFTP hashing requires track_moves=false')
    if method=='windows':
        from integrity.windows import EXE
        helper = integrity.get('windows_helper')
        require(text(helper) and re.fullmatch(EXE,helper),'Expected absolute windows_helper path to BackupHash.exe')
    else:
        require('windows_helper' not in integrity,'windows_helper requires windows hashing')
    for key,default,low,high in [('hash_workers',1,1,4),('source_change_retries',1,0,3),
                                 ('source_change_delay_seconds',30,5,300)]:
        value = integrity.setdefault(key,default)
        require(type(value) is int and low<=value<=high,f'integrity.{key}: out of range')
    require(method!='sftp' or integrity['hash_workers']==1,'SFTP does not launch Windows workers')
    d = data['deletion']
    require(0<=d['percent']<=100 and 0<=d['minimum']<=d['maximum']<=2**63-1,
            'deletion: invalid percent or bounds')
    levels = data['dashboard']['storage_percent']
    require(len(levels)==3 and all(type(n) is int for n in levels)
            and 0<levels[0]<levels[1]<levels[2]<=100, 'dashboard.storage_percent: expected three increasing percentages')
    r = data['recovery']
    require(not r['automatic_repair'] or r['quarantine_corrupt_files'],
            'recovery.automatic_repair requires quarantine_corrupt_files')


@dataclass
class Plan:
    """Keep every mapping for review but enroll only targets of enabled pairs."""
    data: dict
    owners: dict
    storage: list

    @property
    def devices(self):
        """Return the exact mount list for guard and SMART enrollment."""
        return self.storage+self.data['monitor']['extra']

    def selected(self):
        """Preserve pair order for approval numbering and job dispatch."""
        return [(Path(p['destination']),windows_path(p['source']))
                for p in self.data['pair'] if p['enabled']]

    def executable(self):
        """Do not let the transitional engine silently drop requested protections."""
        require(self.selected(),'No enabled pairs')
        require(self.data['pipeline']==DEFAULTS['pipeline'],
                'Custom pipeline settings require service integration')
        require(self.data['thermal']==DEFAULTS['thermal'] and
                all(d['io_policy']=='auto' for d in self.storage),
                'Custom thermal and I/O policies require service integration')
        require(not any(p['enabled'] and 'redundant' in p for p in self.data['pair']),
                'Redundant targets validated. Replication requires Phase 6. No job started.')
        require(not self.data['recovery']['automatic_repair'],'Automatic repair is not implemented')
        require(not self.data['scrub']['enabled'],'Rolling scrubs require Phase 8. Set scrub.enabled=false for primary-only jobs.')
        # The transitional writer still selects its hashing path via track_moves.
        # Never silently substitute another provider for a Phase 4 selection.
        expected = 'powershell' if self.data['remote']['track_moves'] else 'sftp'
        policy = self.data['integrity']
        require(policy['source_hash_method']==expected and policy['hash_workers']==1 and
                policy['source_change_retries']==1 and policy['source_change_delay_seconds']==30,
                'Custom Phase 4 integrity settings require the standalone subsystem until Phase 5.')


def parse(raw):
    """Resolve all pairs before considering whether a single job may start."""
    data = deepcopy(raw)
    table(data,'configuration',('schema_version','remote','storage','pair'),DEFAULTS)
    require(type(data['schema_version']) is int and data['schema_version']==2,
            'schema_version must be integer 2')
    remote = data['remote']
    table(remote,'remote',('host','user','key','known_hosts'),('track_moves',))
    require(text(remote['host']) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*',remote['host']),
            'remote.host: expected hostname without login, scheme or command')
    require(text(remote['user']) and not remote['user'].startswith('-'),'remote.user: invalid login')
    require(type(remote.setdefault('track_moves',True)) is bool,'remote.track_moves: expected boolean')
    for field in ('key','known_hosts'):
        raw_path = remote[field]
        require(text(raw_path) and raw_path.startswith(('/','~/')),f'remote.{field}: expected absolute or ~/ path')
    if 'deletion' in data:
        table(data['deletion'],'deletion',DEFAULTS['deletion'])
    policies(data)
    for group in ('storage','pair'):
        rows = data[group]
        require(isinstance(rows,list) and rows,f'Expected at least one [[{group}]]')
        names = set()
        for index,row in enumerate(rows,1):
            name = row.get('name') if isinstance(row,dict) else None
            require(text(name) and re.fullmatch(r'[a-z0-9][a-z0-9_-]*',name) and name not in names,
                    f'{group}[{index}].name: expected unique lowercase identifier')
            names.add(name)

    # Do not let an unused drive or a monitor-only entry become a writable
    # destination implicitly. Each role is derived from the explicit plan.
    roots,mounts,uuids = {},set(),set()
    for index,device in enumerate(data['storage']+data['monitor']['extra']):
        extra = index>=len(data['storage'])
        label = 'monitor.extra' if extra else 'storage.'+device['name']
        if extra:
            table(device,label,('mount','uuid'))
        else:
            table(device,label,('name','mount','uuid','root'),('minimum_free_gib','io_policy'))
            require(device.setdefault('io_policy','auto') in ('auto','sequential','concurrent'),
                    f'{label}.io_policy: invalid policy')
        mount = directory(device['mount'],label+'.mount',True)
        uuid = device['uuid']
        require(text(uuid) and uuid==uuid.strip() and uuid.lower() not in uuids,
                f'{label}.uuid: missing or duplicate UUID')
        require(mount not in mounts,f'{label}.mount: duplicate mount')
        mounts.add(mount)
        uuids.add(uuid.lower())
        if not extra:
            root = directory(device['root'],label+'.root',True)
            require(mount in root.parents,f'{label}.root: must be strictly below mount')
            distinct(root,set(roots),label)
            roots[root] = device
            reserve = device.setdefault('minimum_free_gib',0)
            require(type(reserve) is int and 0<=reserve<2**63,f'{label}.minimum_free_gib: invalid reserve')

    for root,device in roots.items():
        for mount in mounts-{Path(device['mount'])}:
            require(not mount.is_relative_to(root) and mount not in root.parents,
                    f'{root}: overlaps another declared mount')
    owners,targets,used = {},set(),set()
    for pair in data['pair']:
        label = 'pair.'+pair['name']
        table(pair,label,('name','enabled','source','destination'),('redundant',))
        require(type(pair['enabled']) is bool,f'{label}.enabled: expected boolean')
        windows_path(pair['source'])
        for role in ('destination','redundant'):
            if role not in pair:
                continue
            path = directory(pair[role],label+'.'+role)
            distinct(path,targets,label)
            matching = [r for r in roots if r in path.parents]
            require(len(matching)==1,f'{label}.{role}: expected one storage root')
            root = matching[0]
            require(all(not part.startswith('.') and part not in ('current','history')
                        for part in path.relative_to(root).parts),f'{label}.{role}: reserved directory')
            owners[path] = roots[root]
            if role=='redundant':
                require(owners[path]!=owners[Path(pair['destination'])],
                        f'{label}.redundant: must use different storage')
            if pair['enabled']:
                used.add(owners[path]['name'])
    return Plan(data,owners,[s for s in data['storage'] if s['name'] in used])
