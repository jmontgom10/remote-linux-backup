"""Exercise baseline restart with real local rclone and disposable trees."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import backup
import checkpoints
import dashboard
import moves
from reconcile import file_list


class Checkpoints(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root/'source'
        self.dst = self.root/'current'
        self.marker = self.root/'.verified'
        self.progress = self.root/'.verify-progress'
        for folder in (self.src,self.dst):
            folder.mkdir()
            (folder/'done').write_bytes(b'complete')
            (folder/'# next [1].txt').write_bytes(b'next')
        self.rc = backup.rc

    def verify(self):
        backup.run(self.root,str(self.src),'verify')

    def interrupt(self):
        # Let rclone itself produce a genuine match for only one file,
        # then fail the worker before the second file can be read.
        def partial(*args,**kw):
            if args[0]=='check':
                with file_list(['done']) as paths:
                    self.rc(*args,'--files-from-raw',paths,**kw)
                raise TimeoutError('desktop asleep')
            return self.rc(*args,**kw)
        with patch.object(backup,'rc',side_effect=partial), self.assertRaises(TimeoutError):
            self.verify()
        self.assertEqual(len(checkpoints.load(self.progress)),1)
        self.assertFalse(self.marker.exists())
        with self.assertRaises(RuntimeError):
            backup.ready(self.root,str(self.src))

    def test_resume_only_unfinished_then_next_run_is_fresh(self):
        self.interrupt()
        plans = []
        def record(*args,**kw):
            if args[0]=='check':
                plans.append(args[args.index('--files-from-raw')+1].read_text()
                             if '--files-from-raw' in args else 'full')
            return self.rc(*args,**kw)
        with patch.object(backup,'rc',side_effect=record):
            self.verify()
            self.assertFalse(self.progress.exists())
            backup.ready(self.root,str(self.src))
            self.verify()
        self.assertEqual(plans,['# next [1].txt\n','full'])

    def test_same_size_restored_timestamp_edit_rechecked_on_either_side(self):
        self.interrupt()
        for folder in (self.src,self.dst):
            path = folder/'done'
            stamp = path.stat()
            path.write_bytes(b'changed!')
            os.utime(path,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
            with self.assertRaises(subprocess.CalledProcessError):
                self.verify()
            self.assertFalse(self.marker.exists())
            path.write_bytes(b'complete')
            self.progress.unlink()
            if folder==self.src:
                self.interrupt()

    def test_filtered_resume_cannot_hide_extra_files(self):
        self.interrupt()
        (self.dst/'unexpected').write_text('keep')
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify()
        self.assertFalse(self.marker.exists())
        self.assertEqual((self.dst/'unexpected').read_text(),'keep')

    def test_changed_inventory_during_resume_blocks_publication(self):
        self.interrupt()
        def racing(*args,**kw):
            result = self.rc(*args,**kw)
            if args[0]=='check':
                (self.src/'late').write_text('new')
            return result
        with patch.object(backup,'rc',side_effect=racing), self.assertRaises(moves.SourceChanged):
            self.verify()
        self.assertFalse(self.marker.exists())
        self.assertTrue(self.progress.exists())

    def test_receipts_bound_to_pair_and_windows_change_stamp(self):
        inventory = backup.files(self.dst)
        stamps = {name:'a'*64 for name in inventory}
        def keys(pair):
            return checkpoints.fingerprints(pair,'desk:/D:/test',self.dst,inventory,inventory)
        with patch.dict(checkpoints.REMOTE,track_moves=True), \
                patch.object(moves,'windows_query',return_value=stamps):
            original = keys('original')
            self.assertNotEqual(original['done'],keys('other')['done'])
            stamps['done'] = 'b'*64
            self.assertNotEqual(original['done'],keys('original')['done'])
        with patch.dict(checkpoints.REMOTE,track_moves=False),patch.object(moves,'windows_query') as query:
            self.assertNotEqual(original['done'],keys('original')['done'])
            query.assert_not_called()

    def test_incomplete_match_output_and_torn_checkpoint(self):
        def incomplete(*args,**kw):
            if args[0]=='check':
                kw['stdout'].write(b'done\n')
                return
            return self.rc(*args,**kw)
        with patch.object(backup,'rc',side_effect=incomplete), self.assertRaisesRegex(RuntimeError,'Incomplete'):
            self.verify()
        self.assertFalse(self.marker.exists())
        self.progress.write_bytes(self.progress.read_bytes()[:-1])
        self.assertFalse(checkpoints.load(self.progress))
        self.verify()
        self.assertTrue(self.marker.exists())

    def test_unsafe_checkpoint_never_followed(self):
        target = self.root/'other'
        target.write_text('preserve')
        self.progress.symlink_to(target)
        with self.assertRaisesRegex(RuntimeError,'Unsafe verification'):
            self.verify()
        self.assertEqual(target.read_text(),'preserve')
        self.assertFalse(self.marker.exists())

    def test_resumed_eta_uses_only_fresh_work(self):
        live = dict(mode='verify',resumed_files=4,resumed_bytes=500,comparison_started=0,
                    common=10,comparison_total=1000,checks=1,bytes=200)
        self.assertEqual(dashboard.comparison_progress(live,30),(600,1000,120))
        rows = dashboard.operation(dict(live=live,now=30))
        self.assertIn('VERIFY RESUMED',rows[0])
        self.assertIn('5/10',rows[2])
        live['bytes'] = None
        self.assertEqual(dashboard.comparison_progress(live,30),(500,1000,None))
