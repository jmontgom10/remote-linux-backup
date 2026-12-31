"""Review a schema 2 file or build a separate legacy conversion draft."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import tomllib

from storage_plan import parse, table, require
from storage_checks import preflight


def convert(raw):
    """Preserve v1 locations and monitoring roles without enrolling a replica."""
    data = deepcopy(raw)
    table(data,'legacy configuration',('remote','monitor','storage','pair'),
          ('schedule','integrity','dashboard','deletion'))
    disk = data['storage']
    table(disk,'legacy storage',('root','mount','uuid'))
    root = Path(disk['root'])
    data.update(schema_version=2,storage=[dict(disk,name='primary')])
    require(isinstance(data['pair'],list),'Expected legacy [[pair]] entries')
    for index,item in enumerate(data['pair'],1):
        table(item,'legacy pair',('source','destination','enabled'))
        path = item['destination']
        require(isinstance(path,str) and path.strip(),'Missing legacy destination')
        target = root/path
        require(target!=root,'Legacy destination equals storage.root. Review the container layout manually.')
        item.update(name=f'pair-{index}',destination=str(target))

    # Keep the old source reconciliation calendar distinct from local
    # scrubbing. Never turn a guard-only disk into a backup destination.
    old = data.pop('integrity',{'mode':'every_sync'})
    if old=={'mode':'every_sync'}:
        data['integrity'] = dict(mode='incremental')
    else:
        table(old,'legacy integrity',('mode','full_check_calendar'))
        require(old['mode']=='periodic','Unknown legacy integrity mode')
        data['integrity'] = dict(mode='incremental',full_check_calendar=old['full_check_calendar'])
    data['scrub'] = dict(enabled=False)
    return parse(data)


def render(plan):
    """Serialize the validated scalar fields and arrays in deterministic TOML."""
    lines = ['# Review before use. No backup data or approval markers were migrated.',
             'schema_version = 2']
    def value(v):
        # JSON string quoting is TOML-compatible for these validated paths.
        # Inline tables preserve optional monitor.extra entries.
        if isinstance(v,list):
            return '['+', '.join(value(x) for x in v)+']'
        if isinstance(v,dict):
            return '{'+', '.join(f'{k} = {value(x)}' for k,x in v.items())+'}'
        return json.dumps(v,ensure_ascii=False)

    for key,section in plan.data.items():
        if key=='schema_version':
            continue
        array = isinstance(section,list)
        for row in section if array else [section]:
            lines.extend(['',f'[[{key}]]' if array else f'[{key}]'])
            lines.extend(f'{k} = {value(v)}' for k,v in row.items())
    output = '\n'.join(lines)+'\n'
    require(tomllib.loads(output)==plan.data,'Conversion failed round-trip validation')
    return output


def draft(plan, path):
    """Create an owner-only review file, refusing the live name and existing files."""
    require(path.name!='backup.toml','Use a separate draft filename')
    body = render(plan)
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w',encoding='utf-8') as stream:
        stream.write(body)


def main():
    """Inspect configuration without importing the active installation or starting services."""
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('file',type=Path)
    cli.add_argument('--live',action='store_true',help='check active mounts, backing devices, capacity and local SSH files')
    cli.add_argument('--legacy',action='store_true',help='preview conversion of an unversioned file')
    cli.add_argument('--draft',type=Path,help='write a new private TOML draft with --legacy')
    args = cli.parse_args()
    if args.draft and not args.legacy:
        cli.error('--draft requires --legacy')
    try:
        raw = tomllib.loads(args.file.read_text(encoding='utf-8-sig'))
        plan = convert(raw) if args.legacy else parse(raw)
        if args.legacy:
            print('Conversion preview. Review generated names and source audit policy. Local scrub disabled.')
        for p in plan.data['pair']:
            targets = [f"{role}={plan.owners[Path(p[role])]['name']}:{p[role]}"
                       for role in ('destination','redundant') if role in p]
            print(p['name'],'enabled' if p['enabled'] else 'disabled',*targets)
        print('Schema 2 valid.')
        if args.live:
            bindings = preflight(plan)
            for name,(mount_id,devices) in bindings.items():
                print(name,'mount ID',mount_id,'backing',*sorted(d for d in devices if d.startswith('dev:')))
            print('Live storage checks passed.')
        try:
            plan.executable()
        except ValueError as error:
            print('Review only:',error)
        if args.draft:
            draft(plan,args.draft)
            print('Created',args.draft)
    except (ValueError,TypeError,OSError,RuntimeError,subprocess.SubprocessError) as error:
        cli.error(str(error))


if __name__=='__main__':
    main()
