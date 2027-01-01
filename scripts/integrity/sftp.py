"""Explicit SFTP-only source. Use the caller's guarded rclone capture runner."""
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import tempfile

from .models import Stamp, Reference, Changed, relative


def timestamp(raw):
    """Preserve up to nine fractional digits without a float round-trip."""
    match = re.fullmatch(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)',raw)
    if not match:
        raise ValueError('Invalid SFTP timestamp')
    delta = datetime.fromisoformat(match[1]+match[3])-datetime(1970,1,1,tzinfo=timezone.utc)
    return (delta.days*86400+delta.seconds)*10**9+int((match[2] or '').ljust(9,'0'))


class SFTP:
    def __init__(self, root, run):
        """Require a configured desk remote. Never select this provider after SSH failure."""
        if not root.startswith('desk:/'):
            raise ValueError('Expected desk SFTP remote')
        self.root,self.run = root,run

    def query(self, sizes, hashing=False):
        """Bound reads to literal inventory names. Reject partial checksum replies."""
        if not sizes:
            return {}
        with tempfile.TemporaryDirectory() as folder:
            paths = Path(folder)/'names'
            paths.write_text(''.join(relative(n)+'\n' for n in sizes),encoding='utf-8')
            flags = ('--files-from-raw',str(paths))
            if not hashing:
                output = self.run('lsjson','-R','--files-only',self.root,*flags,capture=True)
                result = {}
                for row in json.loads(output):
                    name,size,mtime = row['Path'],row['Size'],row['ModTime']
                    if (name not in sizes or name in result or type(size)!=int or size<0
                            or not isinstance(mtime,str) or not mtime):
                        raise ValueError('Invalid SFTP metadata')
                    result[name] = Stamp(size,timestamp(mtime))
                return {n:result.get(n,Changed('missing')) for n in sizes}
            before = self.query(sizes)
            valid = {n:s for n,s in sizes.items() if isinstance(before[n],Stamp)}
            if not valid:
                return before
            paths.write_text(''.join(n+'\n' for n in valid),encoding='utf-8')
            output = self.run('hashsum','sha256',self.root,'--download',*flags,capture=True)
            digests = {}
            for line in output.split('\n'):
                if not line:
                    continue
                match = re.fullmatch(r'([0-9a-fA-F]{64})  (.+)',line)
                if not match or match[2] not in valid or match[2] in digests:
                    raise ValueError('Invalid SFTP digest')
                digests[match[2]] = bytes.fromhex(match[1])
            if digests.keys()!=valid.keys():
                raise ValueError('Incomplete SFTP response')
            after = self.query(valid)
            return {n:Reference(before[n],digests[n],'SOURCE_SFTP')
                    if n in valid and before[n]==after[n] and before[n].size==sizes[n]
                    else Changed('source changed') for n in sizes}
