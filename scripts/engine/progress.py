"""Keep durable byte accounting separate from the speculative ETA clock."""
from collections import deque
from threading import Lock
from time import monotonic

from adaptive import MIB
from catalog.connection import require


class Backlog:
    """Coordinator-owned reservations survive until the per-file SQL commit."""

    def __init__(self, settings):
        self.files = settings['staging_files']
        self.capacity = settings['staging_mib'] * MIB
        self.slots = {}

    @property
    def size(self):
        return sum(self.slots.values())

    @property
    def pressure(self):
        """Whichever resource fills first drives backpressure."""
        ratio = max(len(self.slots) / self.files, self.size / self.capacity)
        return 'FULL' if ratio >= 1 else 'HIGH' if ratio >= .75 else 'HALF' if ratio >= .5 else 'LOW'

    def fits(self, size):
        """An oversized head may run alone, even when followed by tiny files."""
        return not self.slots or (len(self.slots) < self.files and self.size + size <= self.capacity)

    def reserve(self, name, size):
        """Charge the eventual file size even for an empty partial."""
        require(name not in self.slots and self.fits(size), 'Invalid staging reservation')
        self.slots[name] = size


class Progress:
    """Count each target once. Only the coordinator can credit a committed file."""

    def __init__(self, sizes, completed, clock=monotonic):
        self.sizes = sizes
        self.total = sum(sizes.values())
        self.done = set(completed)
        self.resumed = self.published = sum(sizes[n] for n in self.done)
        self.reused = 0
        self.carried = 0
        self.partial = {}
        self.lock = Lock()
        self.clock = clock
        self.samples = deque([(clock(), 0, 0)])

    def carry(self, name, stages):
        """Exclude work known before dispatch from the rolling ETA rate.

        Completed hashes and closed candidates reduce the remaining effort.
        They cannot establish how fast this invocation is doing new work.
        """
        size = self.sizes[name]
        self.carried += size * len(stages)
        for stage in stages:
            self.update(name, stage, size)

    def update(self, name, stage, count):
        """Accept absolute positions. Repeated transport reports cannot inflate ETA."""
        with self.lock:
            if name in self.done or name not in self.sizes:
                return
            parts = self.partial.setdefault(name, {})
            parts[stage] = min(self.sizes[name], max(parts.get(stage, 0), count))

    def commit(self, name, reused):
        """Replace all temporary estimates atomically with one proven byte count."""
        with self.lock:
            require(name not in self.done, 'Duplicate completion')
            self.done.add(name)
            self.partial.pop(name, None)
            self.published += self.sizes[name]
            if reused:
                self.reused += self.sizes[name]

    def snapshot(self):
        """Use three equal work units per byte for estimation only.

        The rolling window smooths the transition from download to local hash.
        Keep a sample just outside the window. Coalesce rapid file completions
        so memory consumption is independent of the number of tiny files.
        """
        with self.lock:
            now = self.clock()
            fresh = self.published - self.resumed
            partial = sum(sum(parts.values()) for parts in self.partial.values())
            work = (fresh * 3 + partial - self.carried) / 3
            while len(self.samples) > 1 and self.samples[1][0] <= now - 120:
                self.samples.popleft()
            then, base, prior = self.samples[0]
            elapsed = now - then
            if now - self.samples[-1][0] >= 1:
                self.samples.append((now, fresh, work))
            remaining = self.total - self.resumed - self.carried / 3 - work
            finished = len(self.done) == len(self.sizes)
            eta = None
            if finished:
                eta = 0
            elif elapsed > 0 and work > prior:
                eta = max(1, remaining * elapsed / (work - prior))
            return dict(total_bytes=self.total, published_bytes=self.published,
                        resumed_bytes=self.resumed, reused_bytes=self.reused,
                        published_bps=(fresh - base) / elapsed if elapsed else 0,
                        percent=100 * self.published / self.total if self.total else 100 * int(finished),
                        completed_files=len(self.done), total_files=len(self.sizes),
                        in_flight={n: dict(p) for n, p in self.partial.items()}, eta_seconds=eta)
