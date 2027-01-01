"""Read-only backup-plan entry point. No locks, activation or catalog creation."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
import sqlite3
import subprocess
import sys
import tomllib

from catalog import CatalogError
from integrity.verification import identity, reader
from storage_checks import preflight, capacity
from storage_plan import parse, require
from .inventory import Source, catalog_rows, local
from .planner import plan

HOLD = Path('/var/lib/linux-backup/sync-hold')
DEFAULT = Path(__file__).resolve().parents[2]/'backup.toml'


def snapshot(spec, config, role='primary'):
    """Bind each local listing to a checked catalog and enrolled storage root."""
    root = Path(spec['destination' if role=='primary' else 'redundant'])
    rows,token = catalog_rows(root,spec,config.data['remote'],config.owners[root],role)
    files,dirs = local(root/'current')
    return files,dirs,rows,token


def inspect(spec, config):
    """Double collect inventories around expensive reads to catch a stale plan."""
    root = Path(spec['destination'])
    original = snapshot(spec,config)
    files,dirs,old,token = original
    remote = Source(config.data,spec)
    incoming,folders = remote.scan()
    read = reader(config.data['monitor']['raspberry_pi'])

    def confirm(name,stamp):
        """Never claim local reuse after mutation or incomplete reading."""
        path = root/'current'/name
        require(identity(path)==stamp,'Changed before local hash')
        digest = bytes.fromhex(read(path,None))
        require(identity(path)==stamp,'Changed during local hash')
        return digest

    query = (lambda sizes:remote.worker.query(sizes,True)) if remote.worker else None
    proposal = plan(incoming,files,old,config.data,query,confirm,folders,dirs)
    if 'redundant' in spec:
        second,_,peer,peer_token = snapshot(spec,config,'redundant')
        require(bool(token)==bool(peer_token),'Incomplete replica enrollment')
        if token:
            require(token[0]==peer_token[0] and token[1]!=peer_token[1] and token[2:]==peer_token[2:]
                    and {n:r.local for n,r in peer.items()}==second,'Divergent replica')
        proposal.blockers.append('Primary estimate only. Replication pending Phase 6')
    require(remote.scan()==(incoming,folders),'Source inventory changed. Rerun the preview')
    require(snapshot(spec,config)==original,'Local inventory changed. Rerun the preview')
    return proposal,len(incoming),len(files),bool(token and token[2])


def amount(size):
    """Always include exact bytes for small-file and zero-transfer checks."""
    return f'{size:,} B  ({size/1024**2:,.2f} MiB)'


def display(spec, result, details):
    """Summarize file actions once. Directory groups and cycles are annotations."""
    proposal,count,current,baseline = result
    print(f"\n--- {spec['name']} ---")
    print('Source            ',spec['source'])
    print('Destination       ',spec['destination'])
    print('Catalog           ','Committed' if baseline else 'Initial baseline needed')
    print(f'Inventory          {count:,} source / {current:,} current')
    counts = Counter(a.kind for a in proposal.actions)
    for kind,total in sorted(counts.items()):
        print(f'{kind:<19}{total:,}')
    print(f"Deletion budget    {counts['DELETED']} proposed / {proposal.budget} allowed")
    for label,size in [('Network payload',proposal.network),('Local reuse',proposal.reused),
                       ('History growth',proposal.history),('Additional data',proposal.additional)]:
        print(f'{label:<19}{amount(size)}')
    for src,dst in proposal.directories:
        print('Whole directory   ',src,'->',dst)
    for cycle in proposal.cycles:
        print('Staging cycle     ',' <- '.join(cycle+[cycle[0]]))
    if details:
        for action in proposal.actions:
            if action.kind!='UNCHANGED':
                print(f'{action.kind:<15}',(action.origin+' -> ' if action.origin else '')+action.name)
    for reason in proposal.blockers:
        print('BLOCKED:',reason)


def review(config, pair=None, details=False):
    """Check the full storage plan first, then aggregate capacity across pairs."""
    selected = [p for p in config.data['pair'] if p['enabled'] and (pair is None or p['name']==pair)]
    require(selected,'No matching enabled pair')
    mounts = preflight(config)
    totals = defaultdict(int)
    results = []
    for spec in selected:
        result = inspect(spec,config)
        results.append((spec,result))
        device = config.owners[Path(spec['destination'])]
        totals[device['name']] += result[0].additional
    require(preflight(config)==mounts,'Storage changed during review')
    reasons = []
    for device in config.storage:
        if device['name'] not in totals:
            continue
        try:
            capacity(device,totals[device['name']])
        except ValueError as error:
            reasons.append(str(error))
        else:
            print(f"Storage {device['name']} passed mount and payload capacity checks")
    if any(not result[3] for _,result in results) and any(
            a.kind=='DELETED' for _,result in results for a in result[0].actions):
        reasons.append('Removals require all enabled baselines')
    if pair and len(selected)<len(config.selected()):
        reasons.append('Partial selection. Other pair baselines and capacity omitted')
    try:
        hold = HOLD.read_text().strip()
    except FileNotFoundError:
        hold = None
    if hold is not None:
        reasons.append('Safety hold active: '+hold)
    else:
        print('Safety hold absent')
    for spec,result in results:
        display(spec,result,details)
    for reason in reasons:
        print('BLOCKED:',reason)
    blocked = bool(reasons or any(result[0].blockers for _,result in results))
    print('\nPreview only. No changes applied.' if not blocked else
          '\nBlocked preview. Estimates may be incomplete. No changes applied.')
    return 2 if blocked else 0


def main():
    """Return 0 for a complete preview, 2 for blockers and 1 for invalid evidence."""
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--config',type=Path,default=DEFAULT)
    cli.add_argument('--pair',help='inspect one enabled pair')
    cli.add_argument('--details',action='store_true',help='list proposed file changes')
    args = cli.parse_args()
    try:
        config = parse(tomllib.loads(args.config.read_text(encoding='utf-8-sig')))
        return review(config,args.pair,args.details)
    except subprocess.SubprocessError:
        print('Preview failed. Check storage, SSH and source availability.',file=sys.stderr)
    except (OSError,RuntimeError,CatalogError,sqlite3.Error,ValueError,TypeError,KeyError) as error:
        print('Preview failed:',error,file=sys.stderr)
    return 1
