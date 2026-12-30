"""Further end-to-end checks around the boundary between copy and deletion."""
from pathlib import Path
import os
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import backup
import reconcile


class Reconciliation(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.src = self.root/'source'
        self.src.mkdir()
        self.current = self.root/'current'
        for name in ('keep', 'old', 'other'):
            (self.src/name).write_text(name)
        for mode in ('copy', 'verify'):
            backup.run(self.root, str(self.src), mode)

    def sync(self):
        backup.run(self.root, str(self.src), 'sync')

    def test_unplanned_loss_during_copy_keeps_mirror(self):
        (self.src/'old').unlink()
        real = backup.rclone

        def racing(*args, **kwargs):
            if args[0] == 'copy':
                (self.src/'keep').unlink()
            return real(*args, **kwargs)

        with patch.object(backup, 'rclone', side_effect=racing):
            with self.assertRaisesRegex(RuntimeError, 'Source changed'):
                self.sync()
        self.assertTrue((self.current/'old').is_file())
        self.assertTrue((self.current/'keep').is_file())

    def test_last_second_loss_cannot_expand_deletion_list(self):
        (self.src/'old').unlink()
        real = backup.rclone

        def racing(*args, **kwargs):
            if args[0] == 'sync':
                (self.src/'keep').unlink()
            return real(*args, **kwargs)

        with patch.object(backup, 'rclone', side_effect=racing):
            self.sync()
        self.assertFalse((self.current/'old').exists())
        self.assertEqual((self.current/'keep').read_text(), 'keep')
        self.assertEqual(next((self.root/'history').glob('*/old')).read_text(), 'old')

    def test_same_metadata_replacement_archives_previous_bytes(self):
        file = self.src/'keep'
        ts = file.stat().st_mtime_ns
        file.write_text('edit')
        os.utime(file, ns=(ts,ts))
        self.sync()
        self.assertEqual((self.current/'keep').read_text(), 'edit')
        self.assertEqual(next((self.root/'history').glob('*/keep')).read_text(), 'keep')

    def test_windows_hash_reuses_local_file(self):
        names = ['keep']
        with patch.dict(reconcile.REMOTE, track_moves=True), patch.object(
                reconcile.moves,'windows_hashes',return_value={'keep':'abc'}) as remote:
            self.assertEqual(reconcile.source_hashes(None, 'desk:/D:/Test', names), {'keep':'abc'})
            remote.assert_called_once_with('desk:/D:/Test', names)

    def test_sftp_only_checksum_stream(self):
        # Exercise real hash output parsing with local paths instead of SSH.
        def local(*args, **kwargs):
            return backup.rclone(*(str(self.src) if a=='desk:/D:/Test' else a for a in args), **kwargs)
        for pi in (False,True):
            with patch.dict(reconcile.REMOTE, track_moves=False), patch.object(backup,'PI',pi), \
                    patch('adaptive.sensors',return_value=(68,'ok')) as read:
                result = reconcile.source_hashes(local, 'desk:/D:/Test', ['keep'])
                self.assertEqual(read.called,pi)
                self.assertEqual(result, {'keep':reconcile.moves.digest(self.src/'keep')})

    def test_pi_audit_and_sync_use_paced_mirror_hashes(self):
        with patch.object(reconcile.moves,'PI',True), \
                patch('adaptive.sensors',return_value=(65,'ok')) as read:
            for mode in ('audit','sync'):
                read.reset_mock()
                backup.run(self.root,str(self.src),mode)
                self.assertTrue(read.called,mode)
