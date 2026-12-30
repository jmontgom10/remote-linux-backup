"""Exercise local rclone and simulate the Windows side of the hash protocol."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import backup
import moves

SCRIPTS = Path(backup.__file__).parent
TIME = '2026-01-01T00:00:00Z'


class Files(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root/'source'
        self.dst = self.root/'pair'
        self.current = self.dst/'current'
        for path in (self.src,self.dst,self.current):
            path.mkdir()


class MoveSafety(Files):
    def test_unrelated_sizes_never_open_ssh(self):
        with patch.object(moves,'windows_hashes') as hashes:
            self.assertEqual(moves.plan('desk:/D:/Test',self.current,
                                        {'new':(2,TIME)}, {'old':(1,TIME)}),[])
            hashes.assert_not_called()

    def test_sftp_only_opt_out(self):
        with patch.dict(moves.REMOTE,track_moves=False),patch.object(moves,'windows_hashes') as hashes:
            self.assertFalse(moves.plan('desk:/D:/Test',self.current,
                                        {'new':(1,TIME)}, {'old':(1,TIME)}))
            hashes.assert_not_called()

    def test_ssh_sends_unusual_filenames_as_data(self):
        name = "Sam's [draft]/caf\u00e9 & notes.txt"
        with patch.object(subprocess,'run') as ssh:
            ssh.return_value.stdout = b'0 '+b'A'*64+b'\r\n'
            result = moves.windows_hashes('desk:/D:/Test',[name])
            self.assertEqual(result[name],'a'*64)
            args = ssh.call_args.args[0]
            self.assertIn('-oStrictHostKeyChecking=yes',args)
            self.assertIn('-oBatchMode=yes',args)
            self.assertNotIn(name,' '.join(args))
            data = json.loads(base64.b64decode(ssh.call_args.kwargs['input']))
            self.assertEqual(data,[('D:/Test/'+name).replace('/',chr(92))])

    def test_bad_or_incomplete_hash_response_fails_closed(self):
        one = b'0 '+b'B'*64+b'\n'
        for reply in (b'',one*2,b'0 short\n',one.replace(b'0 ',b'1 ')):
            with self.subTest(reply=reply), patch.object(subprocess,'run') as ssh:
                ssh.return_value.stdout = reply
                with self.assertRaises(ValueError):
                    moves.windows_hashes('desk:/D:/Test',['new'])

    def plan(self):
        (self.current/'old').write_text('data')
        (self.src/'new').write_text('data')
        return moves.plan(str(self.src),self.current,{'new':(4,TIME)},{'old':(4,TIME)})

    def test_target_created_after_plan_is_never_overwritten(self):
        plan = self.plan()
        (self.current/'new').write_text('keep')
        with self.assertRaises(FileExistsError):
            moves.apply(self.current,plan)
        self.assertEqual((self.current/'new').read_text(),'keep')
        self.assertEqual((self.current/'old').read_text(),'data')

    def test_modified_old_file_aborts_move(self):
        plan = self.plan()
        (self.current/'old').write_text('changed after inventory')
        with self.assertRaisesRegex(RuntimeError,'changed before rename'):
            moves.apply(self.current,plan)
        self.assertFalse((self.current/'new').exists())

    def test_partial_move_is_resumable(self):
        for name in ('a','b'):
            (self.current/name).write_text(name)
            (self.src/(name+'2')).write_text(name)
        def pending():
            return moves.plan(str(self.src),self.current,backup.files(self.src),backup.files(self.current))
        plan = pending()
        self.assertEqual(len(plan),2)
        moves.apply(self.current,plan[:1])
        retry = pending()
        self.assertEqual(len(retry),1)
        moves.apply(self.current,retry)
        self.assertEqual({p.name:p.read_text() for p in self.current.iterdir()},{'a2':'a','b2':'b'})


class MirrorRegression(Files):
    # All calls use local filesystem paths. Real rclone decides which files
    # to copy, compare and archive, so these tests can detect silent skips.
    def job(self,mode):
        backup.run(self.dst,str(self.src),mode)

    def baseline(self):
        (self.src/'note').write_text('first')
        self.job('copy')
        self.job('verify')

    def test_copy_preserves_extra_file_and_verification_detects_it(self):
        extra = self.current/'extra'
        extra.write_text('keep')
        (self.src/'note').write_text('first')
        self.job('copy')
        self.assertEqual(extra.read_text(),'keep')
        with self.assertRaises(subprocess.CalledProcessError):
            self.job('verify')
        self.assertFalse((self.dst/'.verified').exists())

    def test_new_copy_requires_new_verification_even_if_unchanged(self):
        self.baseline()
        self.job('copy')
        with self.assertRaisesRegex(RuntimeError,'Verify'):
            self.job('sync')

    def test_retry_keeps_unchanged_inode_and_empty_directory(self):
        (self.src/'empty').mkdir()
        self.baseline()
        before = (self.current/'note').stat().st_ino
        self.job('sync')
        self.assertEqual(before,(self.current/'note').stat().st_ino)
        self.assertTrue((self.current/'empty').is_dir())
        self.assertFalse(list((self.dst/'history').iterdir()))

    def test_same_size_same_timestamp_edit_reaches_mirror(self):
        self.baseline()
        source = self.src/'note'
        mtime = source.stat().st_mtime_ns
        source.write_text('later')
        os.utime(source,ns=(mtime,mtime))
        self.job('sync')
        self.assertEqual((self.current/'note').read_text(),'later',
                         'Sync reported success but the mirror retained stale content')

    def test_source_empties_after_inventory(self):
        # Reproduce the race deterministically at the boundary between
        # inventory and sync. Do not remove anything outside the fixture.
        self.baseline()
        real_rc = backup.rc
        def change_source(*args,**kwargs):
            if args[0]=='sync':
                (self.src/'note').unlink()
            return real_rc(*args,**kwargs)
        with patch.object(backup,'rc',side_effect=change_source):
            try:
                self.job('sync')
            except (RuntimeError,subprocess.CalledProcessError):
                pass
        self.assertTrue((self.current/'note').is_file(),
                        'Empty source after preflight removed the last file from current')


class ExistingScenarios(TestCase):
    # Retain the original end-to-end assertions as independent subprocesses.
    # Expected error logs are useful for debugging, but only show on failure.
    def scenario(self, name):
        result = subprocess.run([sys.executable,str(SCRIPTS/name)],text=True,
                                stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=120)
        self.assertEqual(result.returncode,0,result.stdout)

    def test_recovery_and_locking(self):
        self.scenario('test_backup.py')

    def test_nested_rename_and_duplicates(self):
        self.scenario('test_moves.py')

    def test_cooldown_and_cutoff(self):
        self.scenario('test_adaptive.py')

    def test_calendar_rendering_and_validation(self):
        self.scenario('test_schedule.py')
