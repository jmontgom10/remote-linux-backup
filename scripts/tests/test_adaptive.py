"""Exercise both the temperature policy and the running rclone control loop."""
import hashlib
import os
import telemetry
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from adaptive import Controller, MIB, transfer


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
