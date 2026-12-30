"""Exercise verified reuse with real rclone inventories and disposable files."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from backup import run
from moves import checked


class MoveTests(TestCase):
    def test_nested_rename_and_duplicates(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        tmp = folder.name
        src = Path(tmp)/'source'
        dst = Path(tmp)/'backup'
        dst.mkdir()
        old = src/'old'/'nested'
        old.mkdir(parents=True)
        for i in range(12):
            (old/str(i)).write_text(str(i % 4))
        (src/'keep').write_text('unchanged')
        (src/'one').write_text('1')
        (src/'two').write_text('2')
        def job(mode):
            run(dst, str(src), mode)
        job('copy')
        job('verify')
        mirror = dst/'current'
        original = {(mirror/'old'/'nested'/str(i)).stat().st_ino for i in range(12)}
        (src/'old').rename(src/'renamed')
        (src/'one').rename(src/'edited')
        (src/'edited').write_text('X')
        os.utime(src/'edited', ns=(0,(mirror/'one').stat().st_mtime_ns))
        (src/'two').rename(src/'changed')
        (src/'changed').write_text('Y')

        # Two real removals exceed the one-file budget. No verified move may
        # be committed until the entire plan passes the deletion check.
        with self.assertRaisesRegex(RuntimeError, 'Deletion limit'):
            job('sync')
        self.assertTrue((mirror/'old').exists())
        self.assertFalse((mirror/'renamed').exists())
        (src/'changed').rename(src/'two')
        (src/'two').write_text('2')
        # Make contents unique for the unmatched same-size edit test below.
        (src/'one').write_text('1')
        job('sync')
        self.assertEqual(original, {(mirror/'renamed'/'nested'/str(i)).stat().st_ino for i in range(12)})
        self.assertFalse((mirror/'old').exists())
        self.assertEqual((mirror/'edited').read_text(), 'X')
        (src/'edited').rename(src/'different')
        (src/'different').write_text('Z')
        os.utime(src/'different', ns=(0,(mirror/'edited').stat().st_mtime_ns))
        job('sync')
        self.assertEqual((mirror/'different').read_text(), 'Z')
        self.assertEqual(next((dst/'history').glob('*/edited')).read_text(), 'X')
        job('verify')

    def test_unsafe_move_paths(self):
        with TemporaryDirectory() as folder:
            mirror = Path(folder)
            (mirror/'escape').symlink_to(mirror.parent)
            for name in ('../outside','/absolute','escape/one'):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    checked(mirror,name)
