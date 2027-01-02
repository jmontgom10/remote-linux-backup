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
        with patch.object(reader,'request',return_value='D 3'):
            reader.buffer.extend(b'\x00\n\xffEND\n')
            reader.transfer('a',output)
        self.assertEqual(output.getvalue(),b'\x00\n\xff')
        with patch.object(reader,'request',return_value='D 4'), self.assertRaises(CatalogError):
            reader.transfer('a',output)
        with self.assertRaises(CatalogError):
            reader.request('D','outside')

    def test_reader_explicit_close(self):
        """Do not depend on SSH forwarding EOF to a Windows console."""
        from types import SimpleNamespace
        worker = SimpleNamespace(exe='BackupHash.exe',ssh=[])
        reader = Reader(worker,{},lambda:None)
        with patch('benchtools.reader.subprocess.Popen') as launch:
            child = launch.return_value.__enter__.return_value
            child.wait.return_value = 0
            with reader.connected():
                reader.buffer.extend(b'BYE\n')
            child.stdin.write.assert_called_once_with(b'QUIT\n')
            child.stdin.close.assert_called_once()
