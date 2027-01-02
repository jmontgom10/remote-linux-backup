"""Verify the B01 admission boundary without contacting a live machine."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
from unittest import TestCase
from unittest.mock import patch

from benchtools import b01
from benchtools.reader import Reader
from catalog import CatalogError


class B01(TestCase):
    def test_idle_uses_independent_minute_then_three_minutes(self):
        """An isolated warm startup sample cannot anchor the entire test."""
        seconds = [0]
        def delay(n):
            seconds[0] += n
        def sample(log):
            return (55 if not seconds[0] else 51.5, 'ok')
        with patch.object(b01,'sensors',sample), patch.object(b01.time,'sleep',delay), \
             patch.object(b01.time,'monotonic',lambda:seconds[0]):
            b01.idle(lambda:None)
        self.assertEqual(seconds[0],240)

    def test_deadline_before_any_io(self):
        with patch.object(b01,'trip_identity') as hold:
            for seconds in (-1,100,7300):
                with self.assertRaises(CatalogError):
                    b01.run(b01.time.time()+seconds,'0'*64)
            hold.assert_not_called()

    def test_unchanged_trip_only(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'hold'
            with patch.object(b01,'HOLD',path):
                path.write_bytes(b01.PRIOR_TRIP)
                original = b01.trip_identity()
                path.rename(path.with_suffix('.old'))
                path.write_bytes(b01.PRIOR_TRIP)
                self.assertNotEqual(original,b01.trip_identity())
                path.write_text('USB disconnect')
                with self.assertRaises(CatalogError):
                    b01.trip_identity()

    def test_one_pair_and_one_disk(self):
        data = tomllib.loads(Path('doc/v2/backup.example.toml').read_text())
        data['storage'] = data['storage'][:1]
        data['integrity'].update(source_hash_method='windows',windows_helper=r'C:\test\BackupHash.exe')
        config = b01.configuration(data)
        self.assertEqual(config.selected(),[(b01.TARGET,'desk:/D:/test-backup-data/benchmark')])
        self.assertEqual(config.data['pipeline']['staging_files'],1)
        self.assertEqual(config.storage[0]['io_policy'],'sequential')
        data['storage'][0]['minimum_free_gib'] = 0
        with self.assertRaises(CatalogError):
            b01.configuration(data)

    def test_wrong_destination_never_exempt(self):
        job = object.__new__(b01.IsolatedB01)
        job.root = b01.TARGET.parent
        with self.assertRaises(CatalogError):
            job.check_hold()

    def test_framing_and_size_validation(self):
        reader = Reader(None,{'a':3},lambda:None)
        output = BytesIO()
        reader.buffer.extend(b'D 3\n\x00\n\xffEND\nBYE\n')
        reader.consume(3,output)
        self.assertEqual(output.getvalue(),b'\x00\n\xff')
        reader.buffer.extend(b'D 4\n')
        with self.assertRaises(CatalogError):
            reader.consume(3,output)
        with self.assertRaises(CatalogError):
            reader.transfer('outside',output)

    def test_reader_explicit_close(self):
        """Do not depend on SSH forwarding EOF to a Windows console."""
        from types import SimpleNamespace
        worker = SimpleNamespace(exe='BackupHash.exe',ssh=['ssh'])
        reader = Reader(worker,{'a':0},lambda:None)
        with patch('benchtools.reader.subprocess.Popen') as launch:
            child = launch.return_value.__enter__.return_value
            child.wait.return_value = 0
            child.stdin.write.return_value = len(b'D a\nQUIT\n')
            reader.buffer.extend(b'D 0\nEND\nBYE\n')
            reader.transfer('a',BytesIO())
            child.stdin.write.assert_called_once_with(b'D a\nQUIT\n')

    def test_shared_session_closed_on_failure(self):
        from types import SimpleNamespace
        worker = SimpleNamespace(ssh=['ssh','host'])
        with patch('benchtools.reader.subprocess.run') as run, self.assertRaises(ValueError):
            with Reader(worker,{},lambda:None).connected():
                self.assertIn('-S',worker.ssh)
                raise ValueError()
        self.assertEqual(worker.ssh,['ssh','host'])
        self.assertIn('exit',run.call_args.args[0])
