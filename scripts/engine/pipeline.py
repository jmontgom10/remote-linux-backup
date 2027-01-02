"""Bounded primary pipeline. Only this coordinator may mutate the catalog."""
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack
import json
from pathlib import Path
from time import monotonic

from catalog import now, transaction
from catalog.connection import require
from integrity import Reference, Stamp
from integrity.batching import batches
from .progress import Backlog, Progress
from .publication import admit, publish, receive, verify
from .relocation import relocate


def concurrent(device, mounts, sysfs=Path('/sys/dev/block')):
    """Overlap disk reads and writes only if every backing disk is nonrotating."""
    if device['io_policy'] != 'auto':
        return device['io_policy'] == 'concurrent'
    disks = [key[4:] for key in mounts.get(device['name'], (None, ()))[1]
             if key.startswith('dev:')]
    try:
        return bool(disks) and all((sysfs / disk / 'queue/rotational').read_text().strip() == '0'
                                   for disk in disks)
    except (OSError, UnicodeError):
        return False


def reference(ref, stamp):
    """Refuse stale or incomplete source evidence before starting a transfer."""
    require(isinstance(ref, Reference) and ref.stamp == stamp and
            isinstance(ref.digest, bytes) and len(ref.digest) == 32 and
            ref.provenance in ('SOURCE_WINDOWS', 'SOURCE_POWERSHELL', 'SOURCE_SFTP'),
            'Missing stable reference')


def guarded(budget, fn, *args):
    """Signal peers at the point of failure, even if the coordinator is busy."""
    try:
        budget.check()
        return fn(*args)
    except BaseException as error:
        budget.stop(error)
        raise


class Pipeline:
    """Keep queued work as durable intents. Submit only immediately runnable tasks."""

    def __init__(self, job, generation, mounts):
        self.job = job
        self.budget = job.budget
        self.settings = job.config.data['pipeline']
        self.overlap = concurrent(job.device, mounts)
        self.backlog = Backlog(self.settings)
        self.pending, self.staged = deque(), deque()
        self.running = {}
        self.count = dict(hash=0, transfer=0, verify=0)
        self.next_report = 0
        self.draining = False
        self.generation = generation

    def restore(self):
        """Rebuild all reservations before admitting any new file.

        Handle verified exchanges first. A candidate may already contain the
        predecessor, so never submit these states to an ordinary copy worker.
        """
        job = self.job
        rows = job.db.execute('SELECT * FROM operations WHERE generation_id=? ORDER BY rowid',
                              (self.generation,))
        sizes, done, groups, missing = {}, set(), {}, {}
        recovery, partial = [], []
        for record in rows:
            row = dict(record)
            name, op = row['target_path'], row['operation_id']
            data = json.loads(row['source_identity'])
            require(row['kind'] in ('move','copy','verify') and name not in sizes and
                    row['staging_path'] == '.backup/staging/' + op and len(op) == 32 and
                    all(c in '0123456789abcdef' for c in op), 'Unrecognized operation')
            sizes[name] = data['stamp']['size']
            if row['phase'] == 'complete':
                done.add(name)
                continue
            if row['expected_digest'] is None:
                require(row['phase'] == 'pending' and row['kind'] == 'copy'
                        and data['action'] in ('NEW', 'MODIFIED'), 'Missing journal digest')
                missing[name] = sizes[name]
            if row['kind'] != 'copy':
                groups.setdefault((bool(data['cycle']), data['cycle'] or op), []).append(row)
            elif row['phase'] == 'pending':
                self.pending.append(row)
            else:
                self.backlog.reserve(name, sizes[name])
                if row['phase'] == 'copying':
                    partial.append(row)
                else:
                    recovery.append(row)

        job.progress = self.progress = Progress(sizes, done)
        self.lookahead = set()
        self.batches = (names for names, _ in batches(job.spec['source'], missing, True))
        self.by_name = {r['target_path']: r for r in self.pending}
        for row in self.pending:
            if row['expected_digest'] is not None:
                self.progress.carry(row['target_path'], ('hash',))
        for row in partial:
            candidate = job.store.path(row['staging_path'] + '/candidate')
            self.progress.carry(row['target_path'], ('hash', 'transfer') if candidate.exists() else ('hash',))
        for row in recovery:
            self.progress.carry(row['target_path'], ('hash', 'transfer'))
        self.emit(True)
        for row in recovery:
            publish(job, row)
            self.credit(row)
        for row in partial:
            if admit(job, row):
                self.stage(row)
            else:
                self.pending.appendleft(row)
        for group in groups.values():
            if group[0]['kind'] == 'move':
                relocate(job, group)
            else:
                publish(job, group[0])
            for row in group:
                self.credit(row)

    def emit(self, force=False):
        """Provide periodic structured telemetry without touching installed status."""
        if not self.job.report or (not force and monotonic() < self.next_report):
            return
        self.next_report = monotonic() + (3 if self.job.observer else 30)
        state = self.budget.thermal
        rate, duty = self.budget.limits(self.count['transfer'] and self.count['verify'])
        self.job.report(dict(self.progress.snapshot(), mode=state.mode, temperature=state.temperature,
                             transfer_mib_s=rate, duty=duty, workers=self.count.copy(),
                             reserved_files=len(self.backlog.slots), reserved_bytes=self.backlog.size,
                             pressure=self.backlog.pressure, awaiting_verification=len(self.staged),
                             draining=self.draining))

    def hashes(self, sizes):
        """Time source batches at the provider boundary, outside the SQL transaction."""
        for name in sizes:
            self.job.mark('hash_start', name)
        results = self.job.provider.query(sizes, True)
        for name, ref in results.items():
            if isinstance(ref, Reference):
                self.job.mark('hash_end', name, ref)
        return results

    def credit(self, row):
        """Only called after the per-file or swap transaction has committed."""
        name = row['target_path']
        action = json.loads(row['source_identity'])['action']
        self.progress.commit(name, action in ('MOVED', 'REUSED', 'METADATA_ONLY'))
        self.backlog.slots.pop(name, None)

    def stage(self, row):
        """Revalidate the remote stamp after transfer and before a local read."""
        name = row['target_path']
        self.job.stable(name, json.loads(row['source_identity']))
        self.progress.update(name, 'transfer', self.progress.sizes[name])
        self.staged.append(row)

    def bind(self, names, results):
        """Bind a complete hash batch in one transaction before any dispatch."""
        require(results.keys() == set(names), 'Incomplete source hash batch')
        with transaction(self.job.db):
            for name in names:
                row, ref = self.by_name[name], results[name]
                data = json.loads(row['source_identity'])
                reference(ref, Stamp(**data['stamp']))
                data['method'] = ref.provenance
                row.update(source_identity=json.dumps(data, sort_keys=True), expected_digest=ref.digest)
                changed = self.job.db.execute("""UPDATE operations SET source_identity=?,
                    expected_digest=?,updated_at=? WHERE operation_id=? AND phase='pending'
                    AND expected_digest IS NULL""",
                    (row['source_identity'], ref.digest, now(), row['operation_id']))
                require(changed.rowcount == 1, 'Conflicting reference')
                self.progress.update(name, 'hash', ref.stamp.size)

    def submit(self, lane, item, fn, *args):
        """Bound executor submissions by the number of available workers."""
        self.job.guard()
        future = self.pools[lane].submit(guarded, self.budget, fn, *args)
        self.running[future] = lane, item
        self.count[lane] += 1

    def collect(self):
        """Prioritize verified candidates above new staging and hash results."""
        order = {'verify': 0, 'transfer': 1, 'hash': 2}
        ready = [f for f in self.running if f.done()]
        for future in sorted(ready, key=lambda f: order[self.running[f][0]]):
            lane, item = self.running.pop(future)
            self.count[lane] -= 1
            result = future.result()
            self.job.guard()
            if lane == 'verify':
                publish(self.job, item, result)
                self.credit(item)
            elif lane == 'transfer':
                self.stage(item)
            else:
                self.bind(item, result)

    def dispatch(self):
        """Fill a short write window on HDDs, then drain it in read order.

        At high pressure stop filling even on SSDs. Never wait for a larger
        file to fit while holding a staged file that could release its space.
        """
        active = self.count
        mode = self.budget.thermal.mode
        if mode == 'COOLDOWN':
            if self.job.observer:
                self.job.observer.pressure(False)
            return
        overlap = self.overlap and mode == 'NORMAL'
        head = self.pending[0] if self.pending else None
        ready = head and head['expected_digest'] is not None
        if self.backlog.pressure in ('HIGH', 'FULL') or mode == 'DRAIN' or (
                self.staged and self.pending and head['target_path'] in self.backlog.slots):
            self.draining = True
        if not self.staged and not active['verify'] and not active['transfer']:
            self.draining = False
        if self.staged and (not ready or not self.backlog.fits(self.progress.sizes[head['target_path']])):
            self.draining = True

        if overlap or (self.draining and not active['transfer']):
            limit = self.settings['verification_workers'] if overlap else 1
            while self.staged and active['verify'] < limit:
                row = self.staged.popleft()
                self.submit('verify', row, verify, self.job, row)

        limit = self.settings['transfer_workers'] if overlap else 1
        while (self.pending and mode != 'DRAIN' and not self.draining and
               (overlap or not active['verify']) and active['transfer'] < limit):
            row = self.pending[0]
            name = row['target_path']
            size = self.progress.sizes[name]
            replay = name in self.backlog.slots
            if row['expected_digest'] is None or (not replay and not self.backlog.fits(size)):
                break
            if not replay:
                self.backlog.reserve(name, size)
                require(not admit(self.job, row), 'Unplanned candidate')
            self.pending.popleft()
            self.lookahead.discard(name)
            self.progress.update(name, 'hash', size)
            # Reserve free space for outstanding writers as well as this one.
            outstanding = sum(self.progress.sizes[r['target_path']]
                              for lane, r in self.running.values() if lane == 'transfer')
            self.job.space(size + outstanding)
            self.submit('transfer', row, receive, self.job, row)
            if self.backlog.pressure in ('HIGH', 'FULL'):
                break

        if self.job.observer:
            blocked = False
            if self.pending and self.pending[0]['expected_digest'] is not None and mode != 'DRAIN':
                size = self.progress.sizes[self.pending[0]['target_path']]
                blocked = self.draining or not self.backlog.fits(size)
            self.job.observer.pressure(blocked)

        # Windows does its own bounded parallelism inside a single SSH batch.
        # Keep at most one batch ahead of the head of the transfer queue.
        if self.pending and not active['hash'] and mode != 'DRAIN' and not self.draining:
            if not self.lookahead:
                names = next(self.batches, None)
                if not names:
                    return
                self.lookahead.update(names)
                sizes = {n: self.progress.sizes[n] for n in names}
                self.submit('hash', names, self.hashes, sizes)

    def run(self):
        """Cancel siblings on first failure and join them before releasing locks."""
        self.restore()
        with ExitStack() as stack:
            limits = dict(hash=1, transfer=self.settings['transfer_workers'],
                          verify=self.settings['verification_workers'])
            self.pools = {k: stack.enter_context(ThreadPoolExecutor(v, thread_name_prefix=k))
                          for k, v in limits.items()}
            try:
                while self.pending or self.staged or self.running:
                    self.job.guard()
                    self.collect()
                    self.dispatch()
                    self.emit()
                    if self.running:
                        wait(self.running, timeout=.25, return_when=FIRST_COMPLETED)
                    elif self.pending or self.staged:
                        self.budget.cancel.wait(.25)
                self.emit(True)
            except BaseException as error:
                self.budget.stop(error)
                for future in self.running:
                    future.cancel()
                raise
