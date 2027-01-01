"""Exercise scheduling with synthetic clocks, real disposable files and no live jobs."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, get_ident
from unittest import TestCase
from unittest.mock import patch
import sys
import tomllib

import catalog
from adaptive import MIB
from engine.budget import Budget, Thermal
from engine.pipeline import concurrent
from engine.progress import Backlog, Progress
from integrity.windows import exchange
from storage_plan import DEFAULTS, parse
from test_publication import PublicationFixture


class PipelinePolicy(TestCase):
    def test_count_bytes_and_exclusive_oversize(self):
        queue = Backlog(dict(staging_files=4, staging_mib=64))
        queue.reserve('a', 32*MIB)
        self.assertEqual(queue.pressure, 'HALF')
        queue.reserve('b', 16*MIB)
        self.assertEqual(queue.pressure, 'HIGH')
        self.assertFalse(queue.fits(17*MIB))
        queue.reserve('c', 16*MIB)
        self.assertEqual(queue.pressure, 'FULL')
        self.assertFalse(queue.fits(1))
        queue.slots.clear()
        for n in range(4):
            queue.reserve(n, 0)
        self.assertFalse(queue.fits(0))
        self.assertFalse(queue.fits(65*MIB))
        queue.slots.clear()
        queue.reserve('huge', 65*MIB)
        self.assertFalse(queue.fits(0))
        self.assertEqual(queue.size, 65*MIB)

    def test_auto_requires_all_physical_disks_nonrotating(self):
        device = dict(io_policy='auto', name='disk')
        mounts = dict(disk=(1, {'dev:8:0','dev:8:16','wwn:test'}))
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for disk in ('8:0','8:16'):
                self.assertFalse(concurrent(device, mounts, root))
                file = root/disk/'queue/rotational'
                file.parent.mkdir(parents=True)
                file.write_text('0')
            self.assertTrue(concurrent(device, mounts, root))
            file.write_text('1')
            self.assertFalse(concurrent(device, mounts, root))
            device['io_policy'] = 'concurrent'
            self.assertTrue(concurrent(device, {}, root))
            device['io_policy'] = 'sequential'
            self.assertFalse(concurrent(device, mounts, root))

    def test_invalid_policies(self):
        raw = tomllib.loads(Path('doc/v2/backup.example.toml').read_text())
        for field, value in [('target_c',70), ('resume_c',73), ('cooldown_c',75),
                             ('resume_seconds',900), ('maximum_cooldown_minutes',False)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                parse(dict(raw,thermal={field:value}))
        with self.assertRaises(ValueError):
            parse(dict(raw,pipeline=dict(max_transfer_mib_s=9)))
        raw['storage'][0]['io_policy'] = 'fast'
        with self.assertRaises(ValueError):
            parse(raw)

    def test_heat_drain_continuous_cooling_and_hard_trip(self):
        state = Thermal(DEFAULTS['thermal'])
        for second, temp, mode in [(0,67,'NORMAL'),(1,69,'SINGLE'),(2,71,'DRAIN'),
                                  (3,73,'COOLDOWN'),(4,70,'COOLDOWN'),(63,71,'COOLDOWN'),
                                  (64,70,'COOLDOWN'),(123,70,'COOLDOWN'),(124,70,'SINGLE')]:
            state.sample(temp, second)
            self.assertEqual(state.mode, mode)
        state.sample(60,125)
        state.sample(60,185)
        self.assertEqual(state.level,3)
        state.sample(74,190)
        with self.assertRaisesRegex(SystemExit,'timed out'):
            state.sample(65,1090)
        with self.assertRaisesRegex(SystemExit,'CPU'):
            state.sample(75,1091)

    def test_shared_work_clocks_and_heat_priority(self):
        budget = Budget(DEFAULTS, lambda log:(62,0), lambda:None)
        self.assertEqual(budget.limits(False), (5,65))
        self.assertEqual(budget.limits(True), (2.5,32.5))
        with patch('engine.budget.monotonic',side_effect=[1,2,2.065]):
            with budget.block('write', MIB):
                pass
            with budget.block('read'):
                pass
        self.assertAlmostEqual(budget.due['write'],1.2)
        self.assertAlmostEqual(budget.due['read'],2.1)
        budget.thermal.sample(69,3)
        budget.active.add('read')
        self.assertFalse(budget.ready('write'))
        budget.active.clear()
        budget.thermal.sample(71,4)
        budget.waiters['read'] = 1
        self.assertFalse(budget.ready('write'))
        budget.thermal.sample(73,5)
        self.assertEqual(budget.limits(False),(0,0))
        self.assertFalse(budget.ready('read'))

    def test_partial_eta_never_promotes_unpublished_bytes(self):
        now = 0
        progress = Progress({'prior':900, 'large':300}, ['prior'], lambda:now)
        self.assertIsNone(progress.snapshot()['eta_seconds'])
        for now, stage in [(10,'hash'), (20,'transfer'), (30,'verify')]:
            progress.update('large', stage, 300)
            progress.update('large', stage, 20)
            sample = progress.snapshot()
            self.assertEqual(sample['published_bytes'],900)
            self.assertEqual(sample['percent'],75)
            self.assertEqual(sample['published_bps'],0)
            self.assertEqual(sample['eta_seconds'],max(1,30-now))
        progress.commit('large',False)
        self.assertEqual(progress.snapshot()['eta_seconds'],0)
        self.assertEqual(progress.snapshot()['published_bps'],10)
        self.assertEqual(progress.snapshot()['in_flight'],{})
        with self.assertRaises(catalog.CatalogError):
            progress.commit('large',False)

    def test_replayed_candidate_does_not_set_rate(self):
        now = 0
        progress = Progress({'candidate':300}, [], lambda:now)
        progress.carry('candidate', ('hash','transfer'))
        now = 10
        self.assertIsNone(progress.snapshot()['eta_seconds'])
        progress.update('candidate','verify',150)
        self.assertEqual(progress.snapshot()['eta_seconds'],10)
        self.assertEqual(progress.snapshot()['published_bytes'],0)

    def test_two_partial_files_and_zero_size(self):
        now = 0
        progress = Progress({'x':60,'y':90},[],lambda:now)
        progress.update('x','hash',30)
        progress.update('y','hash',60)
        now = 10
        self.assertEqual(progress.snapshot()['eta_seconds'],40)
        self.assertEqual(progress.snapshot()['percent'],0)
        empty = Progress({'empty':0},[])
        self.assertEqual(empty.snapshot()['percent'],0)
        empty.commit('empty',True)
        self.assertEqual(empty.snapshot()['percent'],100)

    def test_windows_cancel_during_silent_exchange(self):
        cancelled = Event()
        cancelled.set()
        with self.assertRaisesRegex(RuntimeError,'Cancelled'):
            exchange([sys.executable,'-c','import time;time.sleep(5)'],b'x',3,print,cancelled)


class PipelineJob(PublicationFixture):
    """Use a temporary catalog and verify actual restart boundaries."""

    def parallel(self):
        self.config.storage[0]['io_policy'] = 'concurrent'
        self.config.data['pipeline'].update(transfer_workers=2,verification_workers=2)
        self.source.data['b'] = b'second'

    def test_simultaneous_transfers_single_sql_writer(self):
        self.parallel()
        barrier = Barrier(2, timeout=5)
        writers, reports = [], []
        def transfer(name, stream):
            barrier.wait()
            self.source.transfer(name,stream)
        def event(point):
            if point == 'during_sql':
                writers.append(get_ident())
        job = self.job(event,transfer)
        job.report = reports.append
        job.run()
        self.assertEqual(writers,[get_ident()]*2)
        self.assertEqual(reports[0]['published_bytes'],0)
        self.assertEqual(reports[-1]['published_bytes'],11)
        self.assertEqual(reports[-1]['reserved_files'],0)
        self.assertEqual(reports[-1]['percent'],100)

    def test_first_staging_directories_owned_by_coordinator(self):
        self.parallel()
        created = []
        mkdir = Path.mkdir

        def track(path, *args, **kwargs):
            if 'staging' in path.parts:
                created.append(get_ident())
            return mkdir(path, *args, **kwargs)

        with patch.object(Path,'mkdir',track):
            self.job().run()
        self.assertEqual(created,[get_ident()]*3)

    def test_single_slot_prevents_second_transfer_before_commit(self):
        self.parallel()
        self.config.data['pipeline']['staging_files'] = 1
        events = []
        self.job(events.append).run()
        self.assertEqual([e for e in events if e in ('staged','after_sql')],
                         ['staged','after_sql','staged','after_sql'])

    def test_hash_batch_overlaps_transfer(self):
        """Force singleton batches so a tiny pair exercises hash lookahead."""
        self.source.data['b'] = b'second'
        barrier = Barrier(2,timeout=5)
        query = self.source.query

        def singletons(root, sizes, hashing):
            for name in sizes:
                yield [name], b''

        def wait_for_transfer(sizes, hashing=False):
            if hashing and 'b' in sizes:
                barrier.wait()
            return query(sizes,hashing)

        def transfer(name, stream):
            if name == 'album/a':
                barrier.wait()
            self.source.transfer(name,stream)

        with patch('engine.pipeline.batches', singletons), patch.object(
                self.source, 'query', wait_for_transfer):
            self.job(transfer=transfer).run()
        self.assertEqual(self.source.downloads,['album/a','b'])

    def test_sequential_groups_writes_before_reads(self):
        self.parallel()
        self.config.storage[0]['io_policy'] = 'sequential'
        events = []
        self.job(events.append).run()
        self.assertEqual([e for e in events if e in ('staged','verified')],
                         ['staged','staged','verified','verified'])

    def test_failure_cancels_sibling_and_restores_reservations(self):
        self.parallel()
        staged = Event()
        def transfer(name, stream):
            if name == 'b':
                self.assertTrue(staged.wait(5))
                raise ConnectionError('lost source')
            self.source.transfer(name,stream)
        def event(point):
            if point == 'staged':
                staged.set()
        job = self.job(event,transfer)
        with self.assertRaisesRegex(ConnectionError,'lost source'):
            job.run()
        self.assertTrue(job.budget.cancel.is_set())
        reports = []
        retry = self.job()
        retry.report = reports.append
        retry.run()
        self.assertEqual(sorted(self.source.downloads),['album/a','b'])
        self.assertEqual(reports[0]['reserved_bytes'] + reports[0]['resumed_bytes'],11)
        self.assertEqual(reports[-1]['reserved_files'],0)

    def test_death_with_multiple_candidates(self):
        self.source.data['b'] = b'second'
        self.kill_at('verified')
        reports = []
        job = self.job()
        job.report = reports.append
        job.run()
        self.assertEqual(reports[0]['reserved_files'],2)
        self.assertEqual(reports[0]['reserved_bytes'],11)
        self.assertEqual(self.source.downloads,[])

    def test_no_progress_credit_for_uncommitted_rename(self):
        def fail(point):
            if point == 'during_sql':
                raise RuntimeError('rollback')
        job = self.job(fail)
        with self.assertRaisesRegex(RuntimeError,'rollback'):
            job.run()
        self.assertEqual(job.progress.snapshot()['published_bytes'],0)
        retry = self.job()
        retry.run()
        self.assertEqual(retry.progress.snapshot()['published_bytes'],5)

    def test_reference_required_before_download(self):
        query = self.source.query
        def missing(sizes, hashing=False):
            return {} if hashing else query(sizes)
        with patch.object(self.source,'query',missing), self.assertRaisesRegex(
                catalog.CatalogError,'Incomplete source hash'):
            self.job().run()
        self.assertFalse(self.source.downloads)
        self.job().run()
        self.assertEqual(self.source.downloads,['album/a'])

    def test_power_failure_is_fatal_before_transfer(self):
        self.config.data['monitor']['raspberry_pi'] = True
        with patch('engine.recovery.sensors',side_effect=SystemExit('power fault')):
            with self.assertRaisesRegex(SystemExit,'power fault'):
                self.job().run()
        self.assertFalse(self.source.downloads)
