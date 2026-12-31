"""Isolated status regressions. No real service control, SSH or NAS writes."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import backup
import dashboard
import monitor
import telemetry
import status_index
from settings import BASE


class Dashboard(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ('LIVE','STATE'):
            mocked = patch.object(telemetry,name,self.root/name)
            mocked.start()
            self.addCleanup(mocked.stop)
        env = patch.dict(os.environ,STATE_DIRECTORY=str(self.root))
        env.start()
        self.addCleanup(env.stop)

    def snapshot(self):
        with patch.object(monitor,'command',return_value=''):
            return monitor.Monitor().sample()

    def test_screen_geometry_and_controls(self):
        data = self.snapshot()
        data['host'] = 'demo\n\x1b[2J'
        data['pairs'] *= 6
        data['live'] = dict(mode='copy',bytes=100,totalBytes=400,active=[
            dict(name='test\t'+'x'*200,bytes=2,size=3)])
        for page in range(1,6):
            for w,h in [(80,24),(124,42)]:
                rows = dashboard.render(data,page,width=w,height=h)
                self.assertEqual(len(rows),h)
                self.assertTrue(all(len(r)<w and r.isascii() and r.isprintable() for r in rows))
        rows = dashboard.render(data)
        self.assertEqual([i for i,r in enumerate(rows) if r.startswith('---')],[2,5,9,13,19])
        self.assertIn('25.0%',rows[14])
        self.assertIn('66.7%',rows[18])
        self.assertIn('Quit',rows[-1])
        self.assertIn('Resize',dashboard.render(data,width=40)[0])

    def test_progress_tenths_preserve_endpoints_and_column_width(self):
        total = 240*1024**3
        cases = [(None,'--'),(0,'0.0%'),(1,'<0.1%'),(2*1024**3,'0.8%'),
                 (total-1,'99.9%'),(total,'100.0%'),(total+1,'100.0%')]
        for done,expected in cases:
            meter = dashboard.bar(done,total,precise=True)
            self.assertEqual(meter[-6:].strip(),expected)
            self.assertEqual(len(meter),29)
            self.assertEqual(meter.count('#')==20,expected=='100.0%')
        self.assertTrue(dashboard.bar(0,0,precise=True).endswith('--'))
        self.assertTrue(dashboard.bar(25).endswith(' 25%'))

    def test_resumed_progress_on_both_pages(self):
        data = self.snapshot()
        data['live'] = dict(mode='verify',resumed_files=400,resumed_bytes=871495170,
                            bytes=136744143238,comparison_total=257828055429,
                            checks=10369,common=29938,active=[
                            dict(name='project.aup3',size=415563776,bytes=255848448)])
        for page in (1,4):
            rows = dashboard.render(data,page,width=80,height=24)
            overall = next(row for row in rows if 'VERIFY RESUMED' in row)
            single = next(row for row in rows if '61.6%' in row)
            self.assertIn('26.9%',overall)
            self.assertEqual(overall.index('ETA'),single.index('Size'))
            self.assertTrue(all(len(row)<80 for row in rows))

    def test_wrong_uuid_and_missing_mount_never_report_root_capacity(self):
        tree = {'blockdevices':[dict(name='sdx',model='Sample',children=[
            dict(name='sdx1',mountpoint='/test',uuid='wrong')])]}
        specs = [dict(mount='/test',uuid='expected'),dict(mount='/absent',uuid='absent')]
        with patch.object(monitor,'DEVICES',specs),patch.object(monitor,'command',return_value=json.dumps(tree)), \
                patch.object(monitor.shutil,'disk_usage') as usage:
            devices = monitor.devices()
        usage.assert_not_called()
        self.assertEqual([d['state'] for d in devices],['WRONG UUID','MISSING'])
        self.assertEqual(devices[0]['model'],'Sample')

    def test_verification_counts_each_byte_once_and_uses_full_inventory(self):
        data = self.snapshot()
        data['now'] = 130
        # rclone sees only a small queue and accounts for both readers.
        # The file counters, on the other hand, already describe one side.
        data['live'] = dict(mode='verify',start=0,comparison_started=10,
                            comparison_total=1000,bytes=500,totalBytes=510,eta=1,
                            checks=1,common=50,duty=65,thermal='HOLD',
                            active=[dict(name='folder/'+'x'*90+'/song.aup3',bytes=80,size=100)])
        rows = dashboard.render(data)
        self.assertEqual(len(rows),24)
        for i,tokens in [(14,['25.0%','ETA','00:06:00']),(15,['250B/1000B','65%']),
                         (16,['1/50','Elapsed','00:02:10']),(17,['song.aup3']),
                         (18,['80.0%','80B/100B'])]:
            for token in tokens:
                self.assertIn(token,rows[i])
        details = '\n'.join(dashboard.details(data,4,79))
        for token in ('folder/','song.aup3','80.0%','750B'):
            self.assertEqual(details.count(token),1)

    def test_audit_progress_has_separate_clock_and_single_reader(self):
        live = dict(mode='audit',start=0,comparison_started=80,comparison_total=400,
                    comparison_bytes=100,bytes=9999,checking='archive.bin',
                    common=4,compared=2,mismatches=1)
        rows = dashboard.operation(dict(live=live,now=100))
        self.assertIn('25.0%',rows[0])
        self.assertIn('00:01:00',rows[0])
        self.assertIn('100B/400B',rows[1])
        self.assertIn('archive.bin',rows[3])
        self.assertIn('Diffs',rows[2])

    def test_eta_unknown_during_warmup_empty_inventory_errors_and_overrun(self):
        live = dict(mode='verify',comparison_started=0,comparison_total=100,bytes=50)
        for now,changes in [(5,{}),(30,{'bytes':None}),(30,{'bytes':0}),
                            (30,{'comparison_total':0}),(30,{'errors':1}),(30,{'bytes':220})]:
            with self.subTest(now=now,changes=changes):
                data = dict(live=live | changes,now=now)
                rows = dashboard.operation(data)
                self.assertEqual(len(rows),5)
                self.assertRegex(rows[0],r'ETA +--')
        self.assertEqual(dashboard.comparison_progress(live | dict(bytes=220),30)[:2],(100,100))

    def test_audit_reports_progress_inside_large_files(self):
        src = self.root/'source'
        dest = self.root/'dest'
        src.mkdir()
        dest.mkdir()
        (src/'sample').write_bytes(b'a' * 600000)
        for mode in ('copy','verify'):
            backup.run(dest,str(src),mode)
        event = telemetry.read(telemetry.STATE)['pairs'][str(dest)]['latest']
        self.assertEqual(event['comparison_total'],600000)
        samples = []
        def observe(**fields):
            if fields.get('active'):
                samples.append(fields['active'][0])
        with patch('reconcile.time',wraps=time) as clock, \
                patch.object(telemetry,'update',side_effect=observe):
            clock.monotonic.side_effect = iter(range(0,100,3))
            backup.run(dest,str(src),'audit')
        self.assertTrue(any(f['name']=='sample' and 0<f['bytes']<600000 for f in samples))
        self.assertEqual(samples[-1]['bytes'],600000)

    def test_transfer_columns_and_units_stay_fixed(self):
        for width in (79,119):
            for count in (1,21523,10**25):
                data = dict(now=41860,live=dict(mode='copy',start=0,bytes=count,totalBytes=2**35,
                            transfers=count,totalTransfers=count+1,thermal='HOLD',
                            speed=5*1024**2,measured_bps=4*1024**2,limit=3*1024**2))
                rows = dashboard.operation(data,width)
                self.assertEqual(rows[1].index('Speed'),rows[2].index('Elapsed'))
                self.assertEqual(rows[1].index('Limit'),rows[2].index('Thermal'))
                self.assertEqual(rows[1].index('4.0 MiB/s'),rows[2].index('11:37:40'))
                self.assertEqual(rows[1].index('3.0 MiB/s'),rows[2].index('HOLD'))
                self.assertEqual(rows[0].index('ETA'),rows[1].index('Limit'))
                self.assertTrue(all(len(line)<=width for line in rows))
                self.assertNotIn('5.0 MiB/s',rows[1])
        self.assertEqual(dashboard.rate(None),'--')
        self.assertEqual(dashboard.rate(1024),'1.0 KiB/s')
        self.assertEqual(dashboard.rate(2**30),'1.0 GiB/s')

    def test_page_four_has_one_bar_per_active_file(self):
        data = self.snapshot()
        data['live'] = dict(mode='copy',active=[
            dict(name='largest/'+('x'*100)+'/end.bin',size=100,bytes=78),
            dict(name='second.bin',size=50,bytes=12)])
        text = '\n'.join(dashboard.details(data,4,79))
        for token in ('largest/','end.bin','78.0%','second.bin','24.0%'):
            self.assertEqual(text.count(token),1)
        self.assertNotIn('Progress',text)

    def test_headers_align_with_variable_length_data(self):
        data = self.snapshot()
        data['devices'][0].update(name='unusually-long-device-name',model='x'*150,
                                  smart=True,smart_state='OK',temperature=26)
        data['pairs'][0].update(source='x'*120,files=10**18,verified=True,state='HEALTHY')
        for width in (80,132):
            rows = dashboard.render(data,width=width)
            for i,j,a,b in [(6,7,'SMART','PASS'),(10,11,'Verified','Yes'),(10,11,'Status','HEALTHY'),
                            (19,20,'SCHEDULE','Manual'),(19,20,'NEXT RUN','--')]:
                column = rows[i].index(a)
                self.assertTrue(rows[j][column:].startswith(b),rows[j])

    def test_systemd_next_trigger_text_on_pi(self):
        self.assertEqual(monitor.epoch('Wed 2026-12-30 12:00:00 -12'),1798675200)
        self.assertEqual(monitor.epoch('@1798675200'),1798675200)
        self.assertIsNone(monitor.epoch('n/a'))

    def test_cached_devices_and_stale_worker(self):
        telemetry.save(telemetry.LIVE,dict(pid=999999999,mode='copy'))
        with patch.object(monitor,'command',return_value=''),patch.object(monitor,'devices',wraps=monitor.devices) as collect:
            view = monitor.Monitor()
            self.assertFalse(view.sample()['live'])
            view.sample()
            self.assertEqual(collect.call_count,1)
            view.sample(force=True)
            self.assertEqual(collect.call_count,2)

    def test_storage_warning_boundaries(self):
        self.assertEqual(monitor.storage_thresholds({}),[80,90,95])
        with patch.object(monitor,'DATA',{'dashboard':{'storage_percent':[65,75,92]}}):
            self.assertEqual([monitor.storage_level(n) for n in (64,65,74,75,91,92,100)],
                             [0,1,1,2,2,3,3])
        for values in ([80,80,90],[0,1,2],[1,2,101],[True,50,80],[1,2],False):
            with self.assertRaises(SystemExit):
                monitor.storage_thresholds({'dashboard':{'storage_percent':values}})

    def test_timer_and_failed_worker(self):
        raw = ('Id=backup.timer\nActiveState=active\nUnitFileState=enabled\n'
               'TimersCalendar={ OnCalendar=hourly ; next_elapse=... }\nNextElapseUSecRealtime=@1234\n\n'
               'Id=backup.service\nActiveState=failed\nExecMainStatus=1')
        with patch.object(monitor,'command',return_value=raw):
            timers,jobs = monitor.services()
        self.assertEqual(timers['sync']['next'],1234)
        self.assertEqual(timers['sync']['installed'],'hourly')
        self.assertEqual(jobs['backup']['state'],'failed')

    def test_event_retention_and_no_false_success(self):
        event = dict(root='test',identity='id',mode='copy',result='OK',end=1)
        telemetry.record(event)
        for n in range(2,104):
            telemetry.record(dict(event,end=n,result='FAILED'))
        data = telemetry.read(telemetry.STATE)
        self.assertEqual(len(data['events']),100)
        self.assertEqual(data['pairs']['test']['success']['copy'],1)
        self.assertEqual(data['events'][0]['end'],103)

    def test_real_local_copy_verify_and_block(self):
        src = self.root/'source'
        src.mkdir()
        (src/'photo.jpg').write_bytes(b'photo')
        dest = self.root/'mirror'
        dest.mkdir()
        backup.run(dest,str(src),'copy')
        backup.run(dest,str(src),'verify')
        for name in ('extra1','extra2'):
            (dest/'current'/name).write_text('old')
        with self.assertRaises(backup.Blocked):
            backup.run(dest,str(src),'sync')
        pair = telemetry.read(telemetry.STATE)['pairs'][str(dest)]
        self.assertEqual(pair['last_file'],'photo.jpg')
        self.assertEqual(pair['latest']['result'],'BLOCKED')
        self.assertEqual(pair['latest']['protected'],['extra1','extra2'])
        self.assertEqual(set(pair['success']),{'copy','verify'})
        self.assertEqual(status_index.measure(dest/'current'),(11,3))
        self.assertFalse(telemetry.read(telemetry.LIVE))

    def test_status_failure_cannot_stop_backup(self):
        with patch.object(telemetry,'STATE',self.root/'absent'/'status.json'), \
                patch.object(telemetry,'LIVE',self.root/'absent'/'live.json'), \
                patch.dict(os.environ,STATE_DIRECTORY=str(self.root/'absent')):
            with telemetry.operation(self.root,'id','copy'):
                telemetry.update(phase='working')

    def test_command_snapshot_and_json(self):
        cmd = [sys.executable,str(BASE/'scripts/backup-status')]
        rows = subprocess.check_output([*cmd,'--once','--no-color'],text=True).splitlines()
        self.assertEqual(len(rows),24)
        self.assertTrue(all(len(r)<80 for r in rows))
        data = json.loads(subprocess.check_output([*cmd,'--json']))
        self.assertIn('timers',data)
        self.assertIn('pairs',data)
        self.assertNotIn('known_hosts',data)
        self.assertNotEqual(subprocess.run([*cmd,'--interval','0'],capture_output=True).returncode,0)
