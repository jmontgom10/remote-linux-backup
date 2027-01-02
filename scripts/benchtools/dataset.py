"""Generate the same bytes on Windows and Linux without a multi-GiB buffer."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat

MIB = 1024 ** 2
SOURCE = r'D:\test-backup-data\benchmark'
LAYOUT = (('small', 1024, 65536), ('medium', 64, 4*MIB),
          ('large', 4, 128*MIB), ('oversized', 1, 1024*MIB))
SEED = 'linux-backup-benchmark-v1'


def inventory(layout=LAYOUT):
    """Generate literal names internally. Manifest text never selects paths."""
    return {f'{group}/{index:04}.bin': size for group, count, size in layout
            for index in range(count)}


def blocks(name, size):
    """Domain-separate every one-MiB block by relative name and byte offset."""
    for offset in range(0, size, MIB):
        key = f'{SEED}/{name}/{offset}'.encode('ascii')
        yield hashlib.shake_256(key).digest(min(MIB, size - offset))


def ordinary(path, directory=False):
    """Reject redirections including Windows junctions and sparse data files."""
    info = path.lstat()
    flags = getattr(info, 'st_file_attributes', 0)
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or flags & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not directory and (info.st_nlink != 1 or flags & stat.FILE_ATTRIBUTE_SPARSE_FILE))):
        raise ValueError(f'Unsafe benchmark entry {path}')
    return info


def prepare(root, create=False, layout=LAYOUT):
    """Exclusively create a fresh fixture or independently validate every byte.

    A sibling manifest keeps control data out of the measured payload. An
    interrupted create leaves evidence and never authorizes an overwrite.
    """
    if root.name != 'benchmark' or not root.is_absolute():
        raise ValueError('Expected an absolute benchmark directory')
    for parent in reversed(root.parents):
        ordinary(parent, True)
    manifest = root.with_suffix('.manifest.json')
    files = inventory(layout)
    if create:
        if os.path.lexists(manifest):
            raise FileExistsError(manifest)
        if shutil.disk_usage(root.parent).free < sum(files.values()) + 16*MIB:
            raise ValueError('Insufficient dataset space')
        root.mkdir()
        for group, _, _ in layout:
            (root / group).mkdir()
    ordinary(root, True)
    if {p.name for p in root.iterdir()} != {g for g, _, _ in layout}:
        raise ValueError('Unexpected dataset directories')
    actual = set()
    for group, _, _ in layout:
        folder = root / group
        ordinary(folder, True)
        actual.update(f'{group}/{file.name}' for file in folder.iterdir())
    if not create and actual != files.keys():
        raise ValueError('Dataset file list changed')

    records = {}
    for name, size in files.items():
        path = root / name
        if not create and ordinary(path).st_size != size:
            raise ValueError('Incorrect size for ' + name)
        digest = hashlib.sha256()
        with path.open('xb' if create else 'rb') as stream:
            for block in blocks(name, size):
                if create:
                    if stream.write(block) != len(block):
                        raise OSError('Short write')
                elif stream.read(len(block)) != block:
                    raise ValueError('Incorrect content for ' + name)
                digest.update(block)
        if ordinary(path).st_size != size:
            raise ValueError('File changed during preparation')
        records[name] = dict(size=size, sha256=digest.hexdigest())
    document = dict(seed=SEED, files=records)
    if create:
        with manifest.open('x', encoding='utf-8') as output:
            json.dump(document, output, sort_keys=True, indent=2)
    else:
        ordinary(manifest)
        if json.loads(manifest.read_text(encoding='utf-8')) != document:
            raise ValueError('Manifest mismatch')
    return records


def main():
    """The public generator has one fixed destination and no cleanup option."""
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('create', 'validate', 'describe'))
    args = parser.parse_args()
    files = inventory()
    if args.action != 'describe':
        if os.name != 'nt':
            parser.error('Prepare the source on Windows')
        prepare(Path(SOURCE), args.action == 'create')
    print(f'{args.action} OK  {SOURCE}  {len(files)} files  {sum(files.values()) // MIB} MiB')


if __name__ == '__main__':
    main()
