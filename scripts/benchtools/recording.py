"""Opt-in observation of one fresh baseline. This module never launches a job."""
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import json
from threading import Lock
from time import monotonic

from .analysis import render, summarize
from .profiles import profile, toml

STAGES = ('hash_start','hash_end','transfer_start','transfer_end',
          'verify_start','verify_end','published','committed')
ENVIRONMENT = ('version','kernel','machine','os','model','memory_kib','storage_model','filesystem')


def write_csv(path, rows, initial):
    """Keep stable headings for empty or partially completed measurements."""
    fields = dict.fromkeys(initial)
    for row in rows:
        fields.update(dict.fromkeys(row))
    with path.open('x', encoding='utf-8', newline='') as output:
        writer = csv.DictWriter(output, fieldnames=list(fields))
        writer.writeheader()
        writer.writerows(rows)


def write_json(path, data):
    """Create a new artifact only. Never overwrite a previous measurement."""
    with path.open('x', encoding='utf-8') as output:
        json.dump(data, output, indent=2, sort_keys=True, allow_nan=False)


class Recorder:
    """Collect small in-memory tables to avoid competing with measured disk I/O."""

    def __init__(self, name, manifest, sample, winners=(), clock=monotonic):
        self.name, self.settings = name, profile(name, winners)
        self.manifest, self.sample, self.clock = manifest, sample, clock
        self.files = {n: dict(name=n, size=r['size']) for n,r in manifest.items()}
        self.lock = Lock()
        self.system, self.pipeline = [], []
        self.waiting = None
        self.wait_seconds = 0
        self.started = self.summary = None

    def seconds(self):
        """All event times share the same origin, including worker threads."""
        return self.clock()-self.started

    def mark(self, stage, name, reference=None):
        """Only a fresh, manifest-matching baseline can yield a complete result."""
        with self.lock:
            if name not in self.files or stage not in STAGES:
                raise ValueError('Unexpected benchmark operation')
            row = self.files[name]
            index = STAGES.index(stage)
            if stage in row or (index and STAGES[index-1] not in row):
                raise ValueError('Unexpected benchmark stage order')
            if stage == 'hash_end' and (reference.digest.hex() != self.manifest[name]['sha256']
                                        or reference.stamp.size != row['size']):
                raise ValueError('Benchmark source digest mismatch')
            row[stage] = self.seconds()

    def pressure(self, blocked):
        """Measure admission time lost to full or draining staging windows."""
        if blocked and self.waiting is None:
            self.waiting = self.seconds()
        elif not blocked and self.waiting is not None:
            self.wait_seconds += self.seconds()-self.waiting
            self.waiting = None

    def observe(self, temperature, flags, mode):
        """Use guard samples directly. Never query hardware a second time."""
        elapsed = self.seconds()
        row = self.sample(elapsed, temperature, flags)
        self.system.append(dict(row, seconds=elapsed, mode=mode))
        if row.get('kernel_faults'):
            raise RuntimeError('Kernel fault during benchmark')

    def report(self, snapshot):
        """Flatten worker counts and partial bytes without retaining every path."""
        row = dict(snapshot)
        parts = row.pop('in_flight')
        for stage, count in row.pop('workers').items():
            row[stage+'_workers'] = count
            row[stage+'_partial_bytes'] = sum(p.get(stage, 0) for p in parts.values())
        self.pipeline.append(dict(row, seconds=self.seconds()))

    @contextmanager
    def capture(self, job, results, environment):
        """Wrap a caller-owned job, retaining a failure report on exceptions.

        The recorder neither constructs a transport nor changes a guard. The
        launcher is responsible for enrollment, authorization and path checks.
        Only trusted, isolated fixture data belongs in this interface.
        """
        if self.started is not None or job.observer or job.report or job.budget.observe:
            raise ValueError('Observer already configured')
        config = job.config.data
        actual = dict(config['pipeline'], io_policy=job.device['io_policy'],
                      hash_workers=config['integrity']['hash_workers'])
        if any(actual[k] != v for k,v in self.settings.items()):
            raise ValueError('Benchmark profile differs from job settings')
        if not self.files or results.is_symlink() or results.resolve() != results:
            raise ValueError('Expected fresh measurements below a direct results root')
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        root = results / (stamp+'-'+self.name)
        root.mkdir(mode=0o700, parents=True)
        write_json(root/'environment.json', {k: environment.get(k) for k in ENVIRONMENT})
        with (root/'configuration.toml').open('x', encoding='utf-8') as output:
            output.write(toml(self.settings))
        job.observer, job.report, job.budget.observe = self, self.report, self.observe
        failure = None
        self.started = self.clock()
        try:
            yield root
            if any('committed' not in row for row in self.files.values()):
                raise ValueError('Incomplete benchmark manifest')
        except BaseException as error:
            # Exception messages can contain remote paths or credentials.
            failure = type(error).__name__
            raise
        finally:
            job.observer = job.report = job.budget.observe = None
            self.pressure(False)
            self.finish(root, failure)

    def finish(self, root, failure):
        """Compute final ETA errors after timing ends, then persist the report."""
        elapsed = self.seconds()
        files = list(self.files.values())
        for row in files:
            for label, a, b in [('hash_to_transfer','hash_end','transfer_start'),
                                ('verification_wait','transfer_end','verify_start'),
                                ('publication','verify_end','published'),
                                ('catalog','published','committed')]:
                if b in row:
                    row[label+'_s'] = row[b]-row[a]
        result = summarize(files, self.pipeline, self.system, elapsed, failure)
        result.update(profile=self.name, staging_wait_s=self.wait_seconds)
        self.summary = result
        write_csv(root/'system.csv', self.system, ['seconds','cpu_c','mode'])
        write_csv(root/'pipeline.csv', self.pipeline, ['seconds','published_bytes','eta_seconds'])
        write_csv(root/'files.csv', files, ['name','size',*STAGES])
        write_json(root/'summary.json', result)
        with (root/'report.md').open('x', encoding='utf-8') as output:
            output.write(render(result))
