"""Exercise both the temperature policy and the running rclone control loop."""
import hashlib
import os
import signal
import subprocess
import sys
import telemetry
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from adaptive import Controller, MIB, Verification, transfer, verify
import backup
import moves
import dashboard


class VerificationTests(TestCase):
    def test_work_budget_reduces_immediately_and_recovers_one_step(self):
        control = Verification()
        with patch('adaptive.time.monotonic') as clock, patch('adaptive.sensors') as read:
            for now,temp,duty in [(0,55,65),(1,68,65),(3,68,50),(6,69,35),
                                  (9,71,20),(12,73,10),(15,55,10),(72,55,10),
                                  (75,55,20),(78,75,None)]:
                clock.return_value = now
                read.return_value = (temp,'ok')
                if duty is None:
                    with self.assertRaisesRegex(SystemExit,'75'):
                        control.sample()
                else:
                    control.sample()
                    self.assertEqual(control.duty,duty)

    def test_local_sha256_rests_inside_a_file_and_across_files(self):
        with TemporaryDirectory() as folder, patch.object(moves,'PI',True), \
                patch('adaptive.sensors',return_value=(74,'ok')), \
                patch('adaptive.time.monotonic') as clock, patch('adaptive.time.sleep') as rest:
            path = Path(folder)/'blocks'
            data = b'a' * (512*1024)
            path.write_bytes(data)
            digest = moves.batch_digest()
            # Advance by 30 ms per clock read to exhaust a 50 ms work slice.
            clock.side_effect = (i*.03 for i in range(100))
            blocks = []
            self.assertEqual(digest(path,blocks.append),hashlib.sha256(data).hexdigest())
            self.assertEqual(blocks,[256*1024,256*1024])
            self.assertTrue(rest.called)
            path.write_bytes(b'')
            self.assertEqual(digest(path),hashlib.sha256(b'').hexdigest())

    def test_live_comparison_child_resumes_and_preserves_output(self):
        # Exercise real Linux pause/resume signals on a disposable child.
        # Its brief delay outlasts the initial warm work slice.
        send = subprocess.Popen.send_signal
        with patch('adaptive.sensors',return_value=(74,'ok')), \
                patch.object(subprocess.Popen,'send_signal',autospec=True,side_effect=send) as signals:
            text = verify([sys.executable,'-c','import time; time.sleep(.15); print(42)'],capture=True)
        self.assertEqual(text.strip(),'42')
        self.assertEqual([c.args[1] for c in signals.call_args_list[:2]],
                         [signal.SIGSTOP,signal.SIGCONT])

    def test_running_child_is_reaped_on_sensor_failure(self):
        child = subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])
        try:
            with patch('adaptive.telemetry.spawn',return_value=child), \
                    patch('adaptive.sensors',side_effect=[(60,'ok'),OSError('sensor lost')]), \
                    patch.object(Verification,'period',.01), \
                    patch('adaptive.time.monotonic',side_effect=[0,4]):
                with self.assertRaisesRegex(OSError,'sensor lost'):
                    verify(['rclone','check'])
            self.assertIsNotNone(child.poll())
        finally:
            child.kill()
            child.wait()

    def test_real_check_rejects_corruption_and_hot_completion(self):
        with TemporaryDirectory() as folder, patch.object(backup,'PI',True), \
                patch('adaptive.sensors',return_value=(68,'ok')) as read:
            root = Path(folder)
            src = root/'source'
            src.mkdir()
            (src/'file').write_bytes(b'original')
            backup.run(root,str(src),'copy')
            marker = root/'.verified'
            pending = root/'.initializing'
            mirror = root/'current'/'file'
            mirror.write_bytes(b'corrupt!')
            with self.assertRaises(subprocess.CalledProcessError):
                backup.run(root,str(src),'verify')
            self.assertFalse(marker.exists())
            mirror.write_bytes(b'original')
            read.side_effect = [(68,'ok'),(75,'hot')]
            with self.assertRaisesRegex(SystemExit,'75'):
                backup.run(root,str(src),'verify')
            self.assertFalse(marker.exists())
            self.assertTrue(pending.exists())
            read.side_effect = None
            backup.run(root,str(src),'verify')
            self.assertTrue(marker.exists())
            self.assertFalse(pending.exists())

    def test_dashboard_distinguishes_duty_from_progress(self):
        for mode in ('verify','audit'):
            live = dict(mode=mode,duty=35,thermal='REDUCE',checks=3,compared=3,common=4)
            rows = dashboard.operation(dict(live=live,now=0))
            self.assertIn('75.0%',rows[0])
            self.assertIn('35%',rows[1])
            self.assertIn('REDUCE',rows[1])
            self.assertEqual(len(rows),5)


class AdaptiveTests(TestCase):
    def test_cooldown_requires_a_full_minute_and_resets_on_warming(self):
        # The warm sample at 120 seconds interrupts the second cooldown.
        # A new minute must pass before the controller can reach 8 MiB/s.
        controller = Controller()
        for temp, now, expected in [(55,0,5), (62,59,5), (62,60,6), (58,61,6),
                                    (59,120,6), (58,121,6), (58,181,8)]:
            with self.subTest(seconds=now):
                self.assertEqual(controller.update(temp, now)[0], expected)

    def test_rising_thresholds_and_cutoff(self):
        controller = Controller()
        controller.update(55, 0)
        self.assertEqual(controller.update(55, 60), (6, 'cool'))
        # Each speed increase clears the cooldown. The next ten-second
        # sample starts the new minute before we can reach the maximum.
        self.assertEqual(controller.update(55, 70), (6, 'hold'))
        self.assertEqual(controller.update(55, 130), (8, 'cool'))
        for temp, rate in [(60,6), (64,5), (67,4), (69,3), (71,2), (73,1)]:
            with self.subTest(celsius=temp):
                self.assertEqual(controller.update(temp, 200), (rate, 'heat'))
        with self.assertRaisesRegex(SystemExit, '75'):
            controller.update(75, 201)

    def test_live_bandwidth_change_and_checksum(self):
        # Previously this scenario required a source URL, expected hash and
        # mounted NAS. A sparse file lasts beyond two ten-second control ticks
        # at the initial 5 MiB/s and subsequent 2 MiB/s. Only sensor input is
        # synthetic. The process, loopback RPC, rate check and bytes are real.
        with TemporaryDirectory() as folder:
            src = Path(folder)/'source'
            dest = Path(folder)/'copy'
            with src.open('wb') as stream:
                stream.write(b'first block')
                stream.seek(88*MIB)
                stream.write(b'last block')
            with src.open('rb') as stream:
                expected = hashlib.file_digest(stream, 'sha256').digest()
            # Observe actual rclone progress through the private status pipe
            # while the same test exercises the ten-second thermal feedback.
            samples = []
            save = telemetry.save
            def observe(path,data):
                if data.get('active'):
                    samples.append(dict(data))
                save(path,data)
            with patch('adaptive.sensors', return_value=(55, 'throttled=0x0')), \
                    patch.dict(os.environ, STATE_DIRECTORY=folder), \
                    patch.object(telemetry,'LIVE',Path(folder)/'live'), \
                    patch.object(telemetry,'STATE',Path(folder)/'state'), \
                    patch.object(telemetry,'save',side_effect=observe), \
                    telemetry.operation(Path(folder),'sample','copy'):
                transfer(['rclone','copyto','--config','/dev/null','--transfers','1',
                          '--checkers','2','--multi-thread-streams','0','--retries','1',
                          '--stats-log-level','NOTICE',str(src),str(dest)], simulate=True)
            self.assertTrue(any(0 < s['bytes'] < s['totalBytes'] for s in samples))
            self.assertTrue(any(s.get('limit')==2*MIB for s in samples))
            self.assertTrue(any(1.6*MIB < (s.get('measured_bps') or 0) < 2.4*MIB
                                and s['window_seconds']>0 for s in samples))
            self.assertTrue(any(s['active'][0].get('name') for s in samples))
            with dest.open('rb') as stream:
                self.assertEqual(hashlib.file_digest(stream,'sha256').digest(), expected)
