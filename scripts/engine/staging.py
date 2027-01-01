"""Private same-filesystem staging and durable Linux namespace operations."""
import ctypes
import errno
import os
from pathlib import Path
import stat

from catalog.connection import require
from integrity import Mismatch
from integrity.models import relative
from integrity.verification import identity


class Sink:
    """Expose only bounded writes to the transport. Stop on a hold or oversized stream."""

    def __init__(self, output, size, guard, budget, report):
        self.budget, self.report = budget, report
        self.output,self.remaining,self.guard = output,size,guard

    def write(self, block):
        """Limit each write to the outstanding source size and recheck the guard."""
        self.guard()
        require(len(block)<=self.remaining,'Oversized transfer')
        view = memoryview(block)
        for offset in range(0, len(view), 256 * 1024):
            piece = view[offset:offset + 256 * 1024]
            with self.budget.block('write', len(piece)):
                self.guard()
                require(self.output.write(piece) == len(piece), 'Short write')
            self.remaining -= len(piece)
            self.report(len(piece))
        return len(view)

    def flush(self):
        """Permit a transport to drain buffers. Store owns close and fsync."""
        self.output.flush()


def flush(directory):
    """Persist directory entries as well as file contents before advancing SQL."""
    fd = os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def rename(source, target, exchange=False):
    """Try an atomic exchange or a no-clobber rename. Never emulate with overwrite."""
    libc = ctypes.CDLL(None,use_errno=True)
    call = getattr(libc,'renameat2',None)
    if call is None:
        raise OSError(errno.ENOSYS,'renameat2 unavailable')
    if call(-100,os.fsencode(source),-100,os.fsencode(target),2 if exchange else 1):
        error = ctypes.get_errno()
        if exchange and error in (errno.EOPNOTSUPP,errno.ENOSYS,errno.EINVAL):
            return False
        raise OSError(error,os.strerror(error),str(target))
    flush(target.parent)
    if source.parent!=target.parent:
        flush(source.parent)
    return True


class Store:
    """All paths are below one locked, validated pair root. No links or submounts."""

    def __init__(self, root, budget, guard, event):
        self.budget = budget
        self.root = Path(root)
        self.device = self.root.stat().st_dev
        self.read,self.guard,self.event = budget.digest,guard,event

    def tidy(self, slot):
        """Retire only empty private slots. Unexpected evidence must survive."""
        path = self.path(slot+'/candidate').parent
        if path.exists():
            self.guard()
            require(not any(path.iterdir()),'Unexpected evidence in completed slot')
            path.rmdir()
            flush(path.parent)

    def path(self, name, create=False):
        """Check each component before use, including absent destinations on replay."""
        relative(name)
        path = self.root
        for part in name.split('/'):
            path = path/part
            try:
                info = path.lstat()
            except FileNotFoundError:
                if create and path!=self.root/name:
                    self.guard()
                    path.mkdir(mode=0o700)
                    flush(path.parent)
                continue
            require(info.st_dev==self.device and not stat.S_ISLNK(info.st_mode),
                    f'Redirected path {path}')
            if path==self.root/name:
                require(stat.S_ISREG(info.st_mode) and info.st_nlink==1,f'Unsafe file {path}')
            else:
                require(stat.S_ISDIR(info.st_mode),f'Invalid parent {path}')
        return path

    def check(self, path, expected, size, previous=None, report=None):
        """Prove content and stable identity. Never infer success from a filename."""
        self.guard()
        self.path(path.relative_to(self.root).as_posix())
        stamp = identity(path)
        if previous is not None:
            require(tuple(previous)==stamp,f'Unexpected local edit at {path}')
        if (stamp[2]!=size or bytes.fromhex(self.read(path,report))!=expected
                or identity(path)!=stamp):
            raise Mismatch(str(path))
        return stamp

    def shift(self, src, dst, stamp, swap=None):
        """Revalidate both endpoints at the rename boundary under the writer lock."""
        self.guard()
        for path in (src,dst):
            self.path(path.relative_to(self.root).as_posix())
        require(identity(src)==stamp,'Changed rename source')
        if swap is not None:
            require(identity(dst)==swap,'Changed exchange target')
        return rename(src,dst,swap is not None)

    def receive(self, slot, size, write, report):
        """Download once into an exclusive partial. Only a closed file becomes staged.

        After a crash the partial is untrusted. Restart that file from byte
        zero, never a whole generation. Only this operation's private partial
        may be discarded. A completed candidate is never truncated.
        """
        partial = self.path(slot+'/part',True)
        candidate = self.path(slot+'/candidate')
        require(not candidate.exists(),'Unexpected staged candidate')
        if partial.exists():
            self.guard()
            partial.unlink()
            flush(partial.parent)
        self.guard()
        with partial.open('xb') as output:
            write(Sink(output,size,self.guard,self.budget,report))
            output.flush()
            os.fsync(output.fileno())
        stamp = identity(partial)
        require(stamp[2]==size,'Incomplete or oversized transfer')
        self.shift(partial,candidate,stamp)
        self.event('staged')
