"""A single read-only SSH session for B01. Source hashes use their own worker."""
from contextlib import contextmanager
import os
import select
import subprocess
from threading import Lock
from tempfile import TemporaryDirectory
from time import monotonic

from catalog.connection import require



class Reader:
    """Bound all reads to the validated inventory and preserve per-file checks."""
    def __init__(self, worker, sizes, check):
        self.worker, self.sizes, self.check = worker, sizes, check
        self.lock = Lock()
        self.buffer = bytearray()

    @contextmanager
    def connected(self):
        """Reuse a pinned SSH connection while giving each command fresh pipes.

        A private temporary directory prevents unrelated users from attaching.
        The controller owns the master and requests its exit even on failure.
        """
        original = self.worker.ssh
        with TemporaryDirectory() as directory:
            shared = original[:1]+['-S',directory+'/session']+original[1:]
            subprocess.run(shared[:1]+['-M','-N','-f']+shared[1:],check=True,timeout=20)
            try:
                self.worker.ssh = shared
                yield self
            finally:
                self.worker.ssh = original
                subprocess.run(shared[:1]+['-O','exit']+shared[1:],timeout=5,check=False)

    def fill(self):
        """Bound a stalled read independently of the absolute job deadline."""
        end = monotonic()+45
        while monotonic() < end:
            self.check()
            if select.select([self.child.stdout], [], [], .5)[0]:
                block = os.read(self.child.stdout.fileno(), 262144)
                require(block, 'Unexpected EOF from benchmark reader')
                self.buffer.extend(block)
                return
        raise TimeoutError('Benchmark reader stalled')

    def line(self):
        """Consume only the header. Binary payload may share the same pipe read."""
        while b'\n' not in self.buffer:
            require(len(self.buffer) < 128, 'Invalid benchmark header')
            self.fill()
        end = self.buffer.index(10)
        require(end < 128, 'Oversized benchmark header')
        line = self.buffer[:end].decode('ascii')
        del self.buffer[:end+1]
        return line

    def query(self, sizes, hashing=False):
        """Source references must always come from the independent SHA-256 helper."""
        require(all(self.sizes.get(n) == size for n,size in sizes.items()), 'Unplanned file')
        self.check()
        return self.worker.query(sizes, hashing)

    def transfer(self, name, stream):
        """Frame each file by its exact expected size and a final marker."""
        require(name in self.sizes, 'File outside benchmark')
        path = self.worker.exe.removesuffix('BackupHash.exe')+'BenchmarkReaderV2.exe'
        with self.lock, subprocess.Popen(self.worker.ssh+[path],stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,bufsize=0) as child:
            self.child = child
            try:
                self.check()
                # Deliver the entire bounded request at once. Some Windows
                # SSH hosts never forward EOF or a second interactive write.
                request = f'D {name}\nQUIT\n'.encode('ascii')
                require(child.stdin.write(request)==len(request), 'Short reader request')
                self.consume(self.sizes[name],stream)
                require(child.wait(timeout=10)==0, 'Benchmark reader failed')
            finally:
                if child.poll() is None:
                    child.kill()

    def consume(self, remaining, stream):
        """Accept one exact length followed by the reader's closing handshake."""
        require(self.line() == f'D {remaining}', 'Unexpected source size')
        while remaining:
            count = min(remaining, 262144)
            while len(self.buffer) < count:
                self.fill()
            stream.write(bytes(self.buffer[:count]))
            del self.buffer[:count]
            remaining -= count
        require(self.line() == 'END' and self.line() == 'BYE' and not self.buffer,
                'Invalid file trailer')
