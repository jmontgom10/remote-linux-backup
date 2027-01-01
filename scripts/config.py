"""Validate schema 2 configuration and optionally inspect live storage."""
import argparse
import json
from pathlib import Path
import subprocess
import tomllib

from storage_plan import parse, require
from storage_checks import preflight


def render(plan):
    """Serialize the validated scalar fields and arrays in deterministic TOML."""
    lines = [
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
    require(tomllib.loads(output)==plan.data,'Serialization failed round-trip validation')
    return output


def main():
    """Inspect configuration without importing the active installation or starting services."""
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('file',type=Path)
    cli.add_argument('--live',action='store_true',help='check active mounts, backing devices, capacity and local SSH files')
    args = cli.parse_args()
    try:
        raw = tomllib.loads(args.file.read_text(encoding='utf-8-sig'))
        plan = parse(raw)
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
    except (ValueError,TypeError,OSError,RuntimeError,subprocess.SubprocessError) as error:
        cli.error(str(error))


if __name__=='__main__':
    main()
