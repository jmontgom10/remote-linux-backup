"""Isolated status regressions. No real service control, SSH or NAS writes."""
import json
import os
from pathlib import Path
import subprocess
import sys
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
        self.assertIn('25%',rows[14])
        self.assertIn('66%',rows[18])
        self.assertIn('Quit',rows[-1])
        self.assertIn('Resize',dashboard.render(data,width=40)[0])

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
