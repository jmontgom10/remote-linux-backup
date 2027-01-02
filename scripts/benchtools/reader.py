"""A single read-only SSH session for B01. Source hashes use their own worker."""
from contextlib import contextmanager
import os
import select
import subprocess
from threading import Lock
from time import monotonic

from catalog.connection import require
from integrity.windows import decode


class Reader:
    """Bound all reads to the validated inventory and preserve per-file checks."""
    def __init__(self, worker, sizes, check):
        self.worker, self.sizes, self.check = worker, sizes, check
        self.lock = Lock()
        self.buffer = bytearray()

    @contextmanager
    def connected(self):
        """Use the same pinned SSH host, account and directory as BackupHash."""
        path = self.worker.exe.removesuffix('BackupHash.exe')+'BenchmarkReaderV2.exe'
        with subprocess.Popen(self.worker.ssh+[path], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, bufsize=0) as child:
            self.child = child
            try:
                yield self
                # Windows OpenSSH may keep stdin open after an SSH half-close.
                child.stdin.write(b'QUIT\n')
                require(self.line() == 'BYE', 'Missing benchmark reader acknowledgement')
                child.stdin.close()
                require(child.wait(timeout=5) == 0, 'Benchmark reader failed')
            finally:
                if child.poll() is None:
                    child.kill()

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

    def request(self, command, name):
        """Never interpolate filenames into a shell command."""
        self.check()
        require(name in self.sizes and not self.buffer, 'Invalid benchmark request')
        request = f'{command} {name}\n'.encode('ascii')
        require(self.child.stdin.write(request) == len(request), 'Incomplete reader request')
        return self.line()

    def query(self, sizes, hashing=False):
        """Source references must always come from the independent SHA-256 helper."""
        require(all(self.sizes.get(n) == size for n,size in sizes.items()), 'Unplanned file')
        if hashing:
            return self.worker.query(sizes, True)
        with self.lock:
            result = {}
            for name in sizes:
                line = self.request('M', name)
                require(line.startswith('M '), 'Invalid metadata response')
                result[name] = decode(line[2:])
            return result

    def transfer(self, name, stream):
        """Frame each file by its exact expected size and a final marker."""
        with self.lock:
            remaining = self.sizes[name]
            require(self.request('D',name) == f'D {remaining}', 'Unexpected source size')
            while remaining:
                count = min(remaining, 262144)
                while len(self.buffer) < count:
                    self.fill()
                stream.write(bytes(self.buffer[:count]))
                del self.buffer[:count]
                remaining -= count
            require(self.line() == 'END', 'Invalid file trailer')
