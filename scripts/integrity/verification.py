"""Evidence only. The caller owns isolated staging paths and journaled publication."""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import stat
import time

from .models import Changed, Mismatch, Reference, Stamp, relative


def identity(path):
    """Never reuse a staged read after replacement, redirection or metadata changes."""
    s = path.lstat()
    if not path.is_absolute() or path.resolve()!=path or not stat.S_ISREG(s.st_mode):
        raise ValueError('Expected a private regular staging file')
    return s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns


def reader(pi):
    """Share one adaptive duty controller across all files in a Pi job."""
    if pi:
        from adaptive import Verification
        return Verification().digest

    def plain(path,report):
        """Stream bounded reads on hosts without the Raspberry Pi guard."""
        sha = hashlib.sha256()
        with path.open('rb') as stream:
            while block:=stream.read(262144):
                sha.update(block)
                if report:
                    report(len(block))
        return sha.hexdigest()
    return plain


@dataclass(frozen=True)
class Evidence:
    """Only constructed after independent matching reads and stable metadata."""
    reference: Reference
    path: Path
    local: tuple
    observed: bytes

    def accept(self, db, generation, version, timestamp):
        """Record source evidence inside catalog publication after final revalidation."""
        from catalog import records
        stamp = self.reference.stamp
        records.accept(db,generation,version,stamp.size,self.reference.digest,
                       self.reference.provenance,timestamp,stamp.created,
                       stamp.modified if isinstance(stamp.modified,int) else None,stamp.changed)


def revalidate(provider, evidence):
    """Repeat immediately before future publication, outside SQLite transactions."""
    latest = provider.query({n:e.reference.stamp.size for n,e in evidence.items()})
    for name,item in evidence.items():
        if latest[name]!=item.reference.stamp:
            raise Changed(name)
        if identity(item.path)!=item.local:
            raise Mismatch(name)


def verify(provider, sizes, stage, policy, *, pi, report=None, sleep=time.sleep):
    """Verify one bounded work group. Return successful evidence and deferred reasons.

    Stage must return an absolute private path after transfer, flush and close.
    Never mutate current/history here. Only source instability can be retried.
    A changed inventory size requires a new plan before acceptance.
    """
    if not sizes:
        raise ValueError('Empty verification plan')
    pending = {relative(n):size for n,size in sizes.items()}
    read = reader(pi)
    accepted,deferred = {},{}
    for attempt in range(policy['source_change_retries']+1):
        if attempt:
            sleep(policy['source_change_delay_seconds'])
        before = provider.query(pending)
        ready = {n:s for n,s in pending.items() if isinstance(before[n],Stamp)
                 and before[n].size==s}
        references = provider.query(ready,hashing=True) if ready else {}
        staged = {}
        for name in pending:
            ref = references.get(name,before[name])
            if isinstance(ref,Reference) and ref.stamp==before[name]:
                try:
                    staged[name] = Path(stage(name,ref))
                    continue
                except Changed as error:
                    ref = error
            deferred[name] = str(ref) if isinstance(ref,Changed) else 'source changed'

        # Compare source stamps after transfer and again after hashing. Only
        # classify disagreement as an integrity failure when the source is stable.
        after = provider.query({n:pending[n] for n in staged}) if staged else {}
        candidates = {}
        for name,path in staged.items():
            if after[name]!=before[name]:
                deferred[name] = 'source changed during transfer'
                continue
            stamp = identity(path)
            observed = bytes.fromhex(read(path,(lambda count: report(name,count)) if report else None))
            if stamp!=identity(path):
                raise Mismatch(name)
            candidates[name] = Evidence(references[name],path,stamp,observed)
        final = provider.query({n:pending[n] for n in candidates}) if candidates else {}
        for name,item in candidates.items():
            if final[name]!=before[name]:
                deferred[name] = 'source changed during verification'
            elif (item.observed!=item.reference.digest or item.local[2]!=pending[name]
                  or item.local!=identity(item.path)):
                raise Mismatch(name)
            else:
                accepted[name] = item
                deferred.pop(name,None)
        if not deferred:
            break
        pending = {n:sizes[n] for n in deferred}
    return accepted,deferred
