"""Baseline safety and recovery using real rclone on local temporary files."""
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase

from backup import drive, expire, run


class BackupTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)/'dest'
        self.root.mkdir()
        self.src = Path(folder.name)/'source'
        self.current = self.root/'current'

    def job(self, mode):
        run(self.root, str(self.src), mode)

    def baseline(self):
        self.src.mkdir()
        for index in range(30):
            (self.src/str(index)).write_text('original')
        self.job('copy')

    def test_missing_mount(self):
        with self.assertRaises(subprocess.CalledProcessError):
            drive(self.root)

    def test_missing_source(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.job('copy')

    def test_empty_source(self):
        self.src.mkdir()
        with self.assertRaisesRegex(RuntimeError, 'Empty source'):
            self.job('copy')

    def test_corrupt_copy_cannot_authorize_sync(self):
        self.baseline()
        with self.assertRaisesRegex(RuntimeError, 'Verify'):
            self.job('sync')
        # The replacement has the same length. Verification must read bytes.
        (self.current/'1').write_text('corrupt!')
        with self.assertRaises(subprocess.CalledProcessError):
            self.job('verify')
        self.assertFalse((self.root/'.verified').exists())
        (self.current/'1').write_text('original')
        self.job('verify')
        self.assertTrue((self.root/'.verified').is_file())

    def test_competing_pair_lock(self):
        self.baseline()
        self.job('verify')
        with (self.root/'.lock').open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.job('sync')

    def test_deletion_budget_then_restore_and_expire(self):
        # Thirty files allow one deletion. Reject two, then replace one file
        # and verify that the old versions survive in the same generation.
        self.baseline()
        self.job('verify')
        (self.src/'0').unlink()
        (self.src/'1').unlink()
        with self.assertRaisesRegex(RuntimeError, 'Deletion limit'):
            self.job('sync')
        self.assertTrue((self.current/'0').exists())
        (self.src/'1').write_text('replacement')
        (self.src/'new').write_text('added')
        self.job('sync')
        self.assertFalse((self.current/'0').exists())
        self.assertEqual((self.current/'1').read_text(), 'replacement')
        self.assertEqual((self.current/'new').read_text(), 'added')

        history = self.root/'history'
        archived = next(history.glob('*/0'))
        shutil.copy2(archived, self.root/'restored')
        self.assertEqual((self.root/'restored').read_text(), 'original')
        self.assertEqual((archived.parent/'1').read_text(), 'original')
        old = history/'20000101T000000.000000Z'
        old.mkdir()
        os.utime(old,(1,1))
        expire(history)
        self.assertFalse(old.exists())
        self.assertTrue(archived.exists())
