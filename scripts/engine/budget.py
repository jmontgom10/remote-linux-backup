"""One temperature decision and two aggregate work clocks per primary job."""
from bisect import bisect_right
from contextlib import contextmanager
from hashlib import sha256
from threading import Condition, Event, Thread
from time import monotonic

from adaptive import DUTY, LEVELS, MIB
from hardware import check


class Thermal:
    """Heat takes effect immediately. Recovery requires sustained cool readings."""

    def __init__(self, settings):
        self.settings = settings
        # Shift the lower thresholds with the target. A warmer target
        # cannot postpone single-lane operation or the drain threshold.
        target = settings['target_c']
        self.edges = (target - 7, target - 3, target, 69, 71)
        self.level = 2
        self.cool_since = self.paused_at = self.temperature = None

    def sample(self, temp, now):
        """Use monotonic seconds. A warm reading resets only the resume streak."""
        check(0 < temp < 75, f'CPU {temp} C')
        self.temperature = temp
        rules = self.settings
        if temp >= rules['cooldown_c'] and self.paused_at is None:
            self.paused_at = now
            self.cool_since = None
            self.level = 6
        if self.paused_at is not None:
            check(now - self.paused_at < rules['maximum_cooldown_minutes'] * 60,
                  'Thermal cooldown timed out')
            if temp > rules['resume_c']:
                self.cool_since = None
            elif self.cool_since is None:
                self.cool_since = now
            elif now - self.cool_since >= rules['resume_seconds']:
                self.level = max(4, bisect_right(self.edges, temp))
                self.paused_at = self.cool_since = None
            return

        target = bisect_right(self.edges, temp)
        if target > self.level:
            self.level = target
            self.cool_since = None
        elif self.level and temp <= self.edges[self.level - 1] - 2:
            if self.cool_since is None:
                self.cool_since = now
            elif now - self.cool_since >= 60:
                self.level -= 1
                self.cool_since = None
        else:
            self.cool_since = None

    @property
    def mode(self):
        """DRAIN permits existing streams to finish but closes admission."""
        return ('NORMAL', 'NORMAL', 'NORMAL', 'NORMAL', 'SINGLE', 'DRAIN', 'COOLDOWN')[self.level]


class Budget:
    """Charge actual blocks against shared clocks, regardless of pool size."""

    def __init__(self, config, sensor, inspect):
        self.thermal = Thermal(config['thermal'])
        self.limit = config['pipeline']['max_transfer_mib_s']
        self.sensor, self.inspect = sensor, inspect
        self.observe = None
        if not sensor:
            self.thermal.level = 0
        self.cancel = Event()
        self.failure = None
        self.condition = Condition()
        self.due = dict(write=0., read=0.)
        self.waiters = dict(write=0, read=0)
        self.active = set()

    def stop(self, error):
        """Keep the original exception even when sibling workers see cancellation."""
        with self.condition:
            if self.failure is None:
                self.failure = error
            self.cancel.set()
            self.condition.notify_all()

    def check(self):
        """Cooperative cancellation also runs between transport blocks."""
        if self.cancel.is_set():
            raise RuntimeError('Pipeline cancelled') from self.failure

    def sample(self):
        """Poll the hold and mount even while waiting for a remote response."""
        self.inspect()
        temp = flags = None
        if self.sensor:
            temp, flags = self.sensor(False)
            with self.condition:
                self.thermal.sample(temp, monotonic())
                self.condition.notify_all()
        if self.observe:
            self.observe(temp, flags, self.thermal.mode)

    @contextmanager
    def monitor(self):
        """A blocked adapter must never suspend independent safety sampling."""
        def watch():
            try:
                while not self.cancel.wait(3):
                    self.sample()
            except BaseException as error:
                self.stop(error)

        self.sample()
        thread = Thread(target=watch, name='backup-guard')
        thread.start()
        try:
            yield
        except BaseException as error:
            self.stop(error)
        finally:
            self.cancel.set()
            thread.join()
        if self.failure is not None:
            raise self.failure

    def limits(self, overlap):
        """Return aggregate MiB/s and percent duty for this combination of work."""
        level = self.thermal.level
        if level == 6:
            return 0, 0
        divisor = 2 if overlap and level < 4 else 1
        return min(self.limit, LEVELS[level]) / divisor, DUTY[level] / divisor

    def ready(self, lane):
        """Serialize hot blocks and give waiting readers priority in drain mode."""
        if lane in self.active or self.thermal.level == 6:
            return False
        if self.thermal.level >= 4 and self.active:
            return False
        return not (self.thermal.level == 5 and lane == 'write' and self.waiters['read'])

    @contextmanager
    def block(self, lane, count=0):
        """Admit one bounded block per lane. Charge work before waking siblings.

        The write clock accounts for bytes. The read clock accounts for time
        spent reading and hashing. Neither clock accumulates idle burst credit.
        """
        other = 'read' if lane == 'write' else 'write'
        with self.condition:
            self.waiters[lane] += 1
            try:
                while True:
                    self.check()
                    start = monotonic()
                    delay = self.due[lane] - start
                    if delay <= 0 and self.ready(lane):
                        break
                    self.condition.wait(min(delay, .25) if delay > 0 else .25)
                rate, duty = self.limits(other in self.active or self.waiters[other])
                self.active.add(lane)
            finally:
                self.waiters[lane] -= 1
        try:
            yield
        finally:
            with self.condition:
                duration = count / (rate * MIB) if lane == 'write' else (monotonic() - start) * 100 / duty
                self.due[lane] = start + duration
                self.active.remove(lane)
                self.condition.notify_all()

    def digest(self, path, report):
        """Include planning, recovery and predecessor checks in the same budget."""
        digest = sha256()
        with path.open('rb') as stream:
            while True:
                with self.block('read'):
                    chunk = stream.read(256 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                if report:
                    report(len(chunk))
        return digest.hexdigest()
