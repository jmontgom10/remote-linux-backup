"""Disposable benchmark fixtures. Never construct the full workload or launch SSH."""
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import tomllib
from unittest import TestCase
from unittest.mock import patch

from benchtools import analysis, dataset, profiles, system
from benchtools.recording import Recorder, STAGES
from test_publication import PublicationFixture

TINY = (('small', 2, 64), ('large', 1, 101))


class BenchmarkData(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/'benchmark'

    def test_layout_without_materializing_payload(self):
        sizes = dataset.inventory()
        self.assertEqual(len(sizes),1093)
        self.assertEqual(sum(sizes.values()),1856*dataset.MIB)
        self.assertEqual(max(sizes.values()),1024*dataset.MIB)
        self.assertFalse(self.root.exists())

    def test_reproducible_and_exclusive(self):
        first = dataset.prepare(self.root,True,TINY)
        self.assertEqual(first,dataset.prepare(self.root,False,TINY))
        self.assertEqual(len({r['sha256'] for r in first.values()}),3)
        second = self.root.parent/'other'
        second.mkdir()
        self.assertEqual(first,dataset.prepare(second/'benchmark',True,TINY))
        self.assertEqual(len(list(self.root.rglob('*.bin'))),3)
        with self.assertRaises(FileExistsError):
            dataset.prepare(self.root,True,TINY)

    def test_same_size_corruption_and_changed_manifest(self):
        dataset.prepare(self.root,True,TINY)
        manifest = self.root.with_suffix('.manifest.json')
        manifest.write_text('{}')
        with self.assertRaisesRegex(ValueError,'Manifest'):
            dataset.prepare(self.root,False,TINY)
        (self.root/'small/0000.bin').write_bytes(b'x'*64)
        with self.assertRaisesRegex(ValueError,'content'):
            dataset.prepare(self.root,False,TINY)

    def test_extra_entry_and_symlink_refused(self):
        dataset.prepare(self.root,True,TINY)
        (self.root/'small/0000.bin').rename(self.root/'other')
        (self.root/'small/0000.bin').symlink_to(self.root/'other')
        with self.assertRaisesRegex(ValueError,'directories'):
            dataset.prepare(self.root,False,TINY)
        (self.root/'other').rename(self.root.parent/'outside')
        with self.assertRaisesRegex(ValueError,'Unsafe'):
            dataset.prepare(self.root,False,TINY)


class BenchmarkPlans(TestCase):
    def invoke(self,*args):
        """Exercise the actual executable including argument validation."""
        return subprocess.run(['./scripts/backup-benchmark',*args],capture_output=True,text=True,
                              timeout=10)

    def test_read_only_commands(self):
        self.assertEqual(len(self.invoke('--list').stdout.splitlines()),11)
        proposal = json.loads(self.invoke('--dry-run','B01').stdout)
        self.assertFalse(proposal['execution_enabled'])
        self.assertEqual(proposal['settings']['staging_files'],1)
        self.assertTrue(proposal['destination'].endswith('/benchmark/B01'))
        self.assertEqual(self.invoke('--run','B01').returncode,2)
        self.assertEqual(self.invoke('--stop').returncode,2)
        self.assertIn('disabled',self.invoke('--status').stdout)
        self.assertEqual(self.invoke('--report','../../backup.toml').returncode,2)

    def test_previous_winner_required(self):
        for name in profiles.CHANGES:
            if int(name[1:]) >= 6:
                with self.assertRaises(ValueError):
                    profiles.profile(name)
        knobs = profiles.profile('B11',('B04','B07','B08'))
        self.assertEqual(knobs['hash_workers'],4)
        self.assertEqual(knobs['transfer_workers'],2)
        self.assertEqual(knobs['staging_mib'],128)
        self.assertEqual(knobs['max_transfer_mib_s'],6)
        with self.assertRaises(ValueError):
            profiles.profile('B07',('B01','B06'))
        self.assertEqual(tomllib.loads(profiles.toml(knobs)),knobs)

    def test_dangling_hold_is_still_a_hold(self):
        with TemporaryDirectory() as tmp:
            hold = Path(tmp)/'hold'
            hold.symlink_to(Path(tmp)/'missing')
            with patch.object(profiles,'HOLD',hold), patch.object(profiles,'MOUNT',Path(tmp)):
                errors = profiles.preflight(profiles.plan('B02'))
            self.assertIn('Safety hold active',errors)
            self.assertTrue(hold.is_symlink())


def series(temp=63):
    """Simulate six minutes at the three-second sample cadence."""
    return [dict(seconds=i,cpu_c=temp,mode='NORMAL',kernel_faults=0) for i in range(0,361,3)]


class BenchmarkAnalysis(TestCase):
    def test_thermal_boundaries(self):
        for temp, expected in [(65,'EXCELLENT'),(68,'ACCEPTABLE'),(69,'MARGINAL'),
                               (73,'MARGINAL'),(75,'FAILED')]:
            with self.subTest(temp=temp):
                self.assertEqual(analysis.thermal(series(temp),360,None)['grade'],expected)
        self.assertEqual(analysis.thermal(series()[:40],120,None)['grade'],'INCONCLUSIVE')
        self.assertEqual(analysis.thermal(series()[::4],360,None)['grade'],'INCONCLUSIVE')
        self.assertEqual(analysis.thermal(series(),360,'Power')['grade'],'FAILED')

    def test_rolling_window_and_repeated_drains(self):
        rows = series(60)
        for row in rows[20:]:
            row['cpu_c'] = 66
        rows[25]['mode'] = rows[50]['mode'] = 'DRAIN'
        result = analysis.thermal(rows,360,None)
        self.assertEqual(result['sustained_c'],66)
        self.assertEqual(result['mode_seconds']['DRAIN'],6)
        self.assertEqual(result['grade'],'MARGINAL')
        self.assertAlmostEqual(sum(result['band_percent'].values()),100)

    def test_idle_streak(self):
        rows = series(57)
        self.assertTrue(analysis.cooled(rows,55))
        self.assertFalse(analysis.cooled(rows[-60:],55))
        rows[-3]['cpu_c'] = 58
        self.assertFalse(analysis.cooled(rows,55))

    def test_overlap_and_eta(self):
        files = [dict(name=f'small/{i}',size=dataset.MIB,hash_start=0,hash_end=1,
                      transfer_start=1,transfer_end=3,committed=5) for i in range(2)]
        pipeline = [dict(seconds=2,eta_seconds=5)]
        result = analysis.summarize(files,pipeline,[],5,None)
        self.assertEqual(result['published_mib_s'],.4)
        self.assertEqual(result['stage_mib_s']['transfer'],1)
        self.assertEqual(result['effective_workers']['transfer'],2)
        self.assertEqual(pipeline[0]['eta_error_s'],2)

    def test_counter_rates_and_reset(self):
        data = dict(ticks=100,idle=20,iowait=5,busy_ms=1500,read=300,write=600,
                    rx=30,tx=90,swap_in=6,swap_out=0)
        zero = dict.fromkeys(data,0)
        rates = system.rates(zero,data,3)
        self.assertEqual(rates['cpu_percent'],75)
        self.assertEqual(rates['disk_busy_percent'],50)
        self.assertEqual(rates['write_per_s'],200)
        self.assertEqual(system.rates(data,zero,3),{})

    def test_smart_requires_matching_uuid(self):
        with TemporaryDirectory() as tmp:
            cache = Path(tmp)/'smart'
            cache.write_text(json.dumps({'disk':dict(uuid='a',last=dict(temperature=32,measured=1))}))
            with patch.object(system,'CACHE',cache):
                self.assertEqual(system.smart('disk','b'),{})
                self.assertEqual(system.smart('disk','a')['disk_c'],32)


class BenchmarkCapture(PublicationFixture):
    """Use the real SQLite and publication boundaries with five synthetic bytes."""
    def recorder(self, name='B02', faults=0):
        manifest = {n:dict(size=len(data),sha256=sha256(data).hexdigest())
                    for n,data in self.source.data.items()}
        return Recorder(name,manifest,lambda *args:dict(cpu_c=58,kernel_faults=faults))

    def test_complete_artifacts_and_report_cli(self):
        job = self.job()
        recorder = self.recorder()
        with recorder.capture(job,self.base/'benchmark-results',dict(key='hidden')) as root:
            job.run()
        self.assertEqual({p.name for p in root.iterdir()},
                         {'environment.json','configuration.toml','system.csv','pipeline.csv',
                          'files.csv','summary.json','report.md'})
        self.assertNotIn('hidden',(root/'environment.json').read_text())
        with (root/'files.csv').open() as stream:
            row = next(csv.DictReader(stream))
        times = [float(row[key]) for key in STAGES]
        self.assertEqual(times,sorted(times))
        self.assertEqual(recorder.summary['published_bytes'],5)
        self.assertEqual(recorder.summary['grade'],'INCONCLUSIVE')
        self.assertIsNone(job.observer)
        output = subprocess.check_output(['./scripts/backup-benchmark','--report'],
                                         env=dict(os.environ,HOME=str(self.base)),text=True)
        self.assertIn('5 bytes',output)

    def test_manifest_failure_before_transfer(self):
        job = self.job()
        recorder = self.recorder()
        recorder.manifest['album/a']['sha256'] = '0'*64
        with self.assertRaisesRegex(ValueError,'digest'):
            with recorder.capture(job,self.base/'results',{}) as root:
                job.run()
        self.assertEqual(recorder.summary['grade'],'FAILED')
        self.assertFalse(self.source.downloads)
        self.assertTrue((root/'report.md').exists())

    def test_sql_rollback_gets_no_credit(self):
        def fail(stage):
            if stage == 'during_sql':
                raise RuntimeError('sensitive message')
        job = self.job(fail)
        recorder = self.recorder()
        with self.assertRaises(RuntimeError):
            with recorder.capture(job,self.base/'results',{}) as root:
                job.run()
        self.assertEqual(recorder.summary['published_bytes'],0)
        self.assertNotIn('sensitive',(root/'summary.json').read_text())

    def test_kernel_fault_cancels_job(self):
        recorder = self.recorder(faults=1)
        job = self.job()
        with self.assertRaisesRegex(RuntimeError,'Kernel fault'):
            with recorder.capture(job,self.base/'results',{}):
                job.run()
        self.assertFalse(self.a.exists())

    def test_profile_mismatch_rejected_before_output(self):
        with self.assertRaisesRegex(ValueError,'profile'):
            with self.recorder('B01').capture(self.job(),self.base/'results',{}):
                self.fail('Unexpected capture')
        self.assertFalse((self.base/'results').exists())
