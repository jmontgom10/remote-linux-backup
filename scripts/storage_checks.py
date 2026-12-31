"""Read-only Linux mount and physical topology preflight for schema 2."""
import json
import os
from pathlib import Path
import subprocess

from storage_plan import require, directory


def physical_disks(tree):
    """Union all backing disks when a mapper or RAID node occurs under multiple parents."""
    backing = {}
    unknown = set()

    def walk(node, disks):
        """Carry kernel disk numbers and any stable WWN through the dependency tree."""
        kind, number = node['type'],node['maj:min']
        if kind=='disk':
            # Virtual disks without a hardware device (loop, RAM, etc.)
            # cannot establish independent failure domains.
            disks = {'dev:'+number} if node.get('physical',False) else set()
            if disks and node.get('wwn'):
                disks.add('wwn:'+node['wwn'].lower())
        elif kind not in ('part','crypt','lvm','dm','mpath','md','linear') and not kind.startswith('raid'):
            disks = set()
        if not disks:
            unknown.add(number)
        backing.setdefault(number,set()).update(disks)
        for child in node.get('children',[]):
            walk(child,disks)

    for node in tree:
        walk(node,set())
    return {n:ids for n,ids in backing.items() if n not in unknown}


def read_topology():
    """Use kernel major/minor IDs to join findmnt to the complete lsblk tree."""
    def read(*args):
        return json.loads(subprocess.check_output(args,text=True,timeout=15))

    mounts = read('findmnt','-J','-l','-o','TARGET,UUID,MAJ:MIN,FSROOT,ID,FSTYPE')['filesystems']
    tree = read('lsblk','-J','-o','NAME,TYPE,MAJ:MIN,WWN')['blockdevices']
    for disk in tree:
        if disk['type']=='disk':
            disk['physical'] = (Path('/sys/dev/block')/disk['maj:min']/'device').exists()
    return mounts,physical_disks(tree)


def inspect(plan, mounts, disks):
    """Reject missing, aliased, redirected and physically overlapping storage."""
    active = {}
    for device in plan.devices:
        target = device['mount']
        rows = [m for m in mounts if m['target']==target]
        require(len(rows)==1,f'{target}: missing or stacked mount')
        row = rows[0]
        number = row['maj:min']
        require(row['uuid']==device['uuid'],f'{target}: wrong filesystem UUID')
        require(row['fsroot']=='/' and sum(m['maj:min']==number and m['fsroot']=='/' for m in mounts)==1,
                f'{target}: bind or duplicate filesystem mount')
        if 'root' not in device:
            continue
        # A multi-device filesystem may conceal dependencies from lsblk.
        # Accept only known single-block-device filesystems on known disks.
        require(row['fstype'] in ('ext2','ext3','ext4','xfs') and disks.get(number),
                f'{target}: unknown physical backing or unsupported filesystem')
        root = Path(device['root'])
        for m in mounts:
            child = Path(m['target'])
            if Path(target) in child.parents and (root.is_relative_to(child) or child.is_relative_to(root)):
                # ProtectSystem=strict may expose a root through a self-bind.
                same = (child==root and m['maj:min']==number and
                        m['fsroot']=='/'+str(root.relative_to(target)))
                require(same,f'{target}: unexpected nested mount {child}')
        active[device['name']] = (row['id'],frozenset(disks[number]))

    for pair in plan.data['pair']:
        if not pair['enabled'] or 'redundant' not in pair:
            continue
        primary,replica = [plan.owners[Path(pair[k])]['name'] for k in ('destination','redundant')]
        require(active[primary][1].isdisjoint(active[replica][1]),
                f"pair.{pair['name']}: primary and redundant share physical storage")
    return active


def capacity(device, additional=0):
    """Reserve the configured headroom on the filesystem that will receive the data."""
    # ProtectSystem=strict makes the parent mount read-only while
    # ReadWritePaths grants access to the storage root. Before installation
    # that root may still be absent, so probe its closest existing ancestor.
    target = Path(device['root'])
    mount = Path(device['mount'])
    while target != mount and mount in target.parents and not target.exists():
        target = target.parent
    fs = os.statvfs(target)
    free = fs.f_bavail*fs.f_frsize
    require(not fs.f_flag & os.ST_RDONLY and free>0 and
            free>=device['minimum_free_gib']*1024**3+additional and
            (not fs.f_files or fs.f_favail>0),f"{device['mount']}: read-only, out of inodes or insufficient free space")


def preflight(plan, credentials=True):
    """Check all active targets without creating directories, connecting or mounting."""
    require(plan.storage,'No enabled pairs')
    for device in plan.devices:
        directory(device['mount'],'mount',True)
        if 'root' in device:
            directory(device['root'],'storage.root',True)
    for pair in plan.data['pair']:
        if pair['enabled']:
            for role in ('destination','redundant'):
                if role in pair:
                    path = directory(pair[role],role)
                    for name in ('current','history','.backup'):
                        directory(str(path/name),role+'.'+name)
                    for name in ('.verified','.initializing','.lock','.verify-progress'):
                        require(not (path/name).is_symlink(),f'{role}: redirected {name}')
    result = inspect(plan,*read_topology())
    for device in plan.storage:
        capacity(device)
    if credentials:
        for field in ('key','known_hosts'):
            path = Path(plan.data['remote'][field]).expanduser()
            require(path.is_file() and os.access(path,os.R_OK),f'remote.{field}: expected readable regular file')
    return result
