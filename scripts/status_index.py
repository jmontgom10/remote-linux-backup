"""One local metadata pass during installation. No source access or file reads."""
from pathlib import Path
import os
import time

import backup
from settings import DATA, ROOT, owner
import telemetry


def measure(path):
    """Count logical bytes and files without following directory links."""
    def failed(error):
        """Propagate read errors rather than recording a partial inventory."""
        raise error
    total = count = 0
    if path.exists():
        for folder,_,files in os.walk(path,onerror=failed):
            for name in files:
                info = (Path(folder)/name).lstat()
                total += info.st_size
                count += 1
    return total,count


def index():
    """Seed status records for existing mirrors during installation."""
    # Validate disabled paths separately. A stale configuration must never
    # make an indexer walk outside the permitted root, even through a link.
    backup.drive()
    data = telemetry.read(telemetry.STATE)
    pairs = data.setdefault('pairs',{})
    for spec in DATA['pair']:
        if not spec['enabled']:
            continue
        root = ROOT/spec['destination']
        if (not root.is_relative_to(owner(root)['root']) or root.resolve()!=root
                or any((root/name).is_symlink() for name in ('current','history'))):
            continue
        key = backup.identity('desk:/'+spec['source'].replace(chr(92),'/').rstrip('/'),root)
        pair = pairs.setdefault(str(root),{})
        if pair.get('identity') != key:
            pair.clear()
        if (root/'current').is_dir():
            size,count = measure(root/'current')
            history,_ = measure(root/'history')
            pair.update(identity=key,size=size,files=count,history=history,measured=time.time())
    telemetry.save(telemetry.STATE,data)


if __name__ == '__main__':
    index()
