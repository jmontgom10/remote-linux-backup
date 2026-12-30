"""Exercise the deletion review workflow exclusively on disposable data."""
from contextlib import redirect_stderr, redirect_stdout
import fcntl
from io import StringIO
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import backup
import moves
import reconcile
from settings import deletion_policy


class Protection(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.current = self.root/'current'
        self.src = self.root/'windows'
        for folder in (self.current, self.src):
            folder.mkdir()
            (folder/'keep').write_text('same')
        (self.root/'.verified').write_text(backup.identity(str(self.src)))
        for name in ('file2.txt','file3.txt'):
            (self.current/name).write_text('saved')

    def job(self, mode, token=None):
        return backup.run(self.root, str(self.src), mode, token)

    def test_budget_bounds_and_zero(self):
        policy = dict(percent=10,minimum=2,maximum=9)
        with patch.object(backup,'DELETION',deletion_policy({'deletion':policy})):
            self.assertEqual([backup.budget(n) for n in (1,39,500)], [2,3,9])
        with patch.object(backup,'DELETION',dict(percent=0,minimum=0,maximum=0)):
            self.assertEqual(backup.budget(1000),0)
        for bad in ({},dict(policy,percent=True),dict(policy,percent=101),
                    dict(policy,minimum=-1),dict(policy,maximum=1),dict(policy,extra=2)):
            with self.assertRaises(SystemExit):
                deletion_policy({'deletion':bad})

    def test_block_review_approve_and_replay(self):
        log = StringIO()
        with redirect_stdout(log), self.assertRaises(backup.Blocked):
            self.job('sync')
        for name in ('file2.txt','file3.txt'):
            self.assertIn(f'Protected: {name!r}',log.getvalue())
        token = self.job('review')
        self.assertFalse((self.root/'history').exists())
        self.assertEqual(len(list(self.current.iterdir())),3)
        self.job('approve',token)
        self.assertEqual(list(self.current.iterdir()),[self.current/'keep'])
        for name in ('file2.txt','file3.txt'):
            self.assertEqual(next((self.root/'history').glob('*/'+name)).read_text(),'saved')
        with self.assertRaises(backup.Blocked):
            self.job('approve',token)

    def test_changed_plan_cannot_authorize_even_one_removal(self):
        token = self.job('review')
        (self.src/'new').write_text('different length')
        with self.assertRaises(backup.Blocked):
            self.job('approve',token)
        self.assertFalse((self.current/'new').exists())
        token = self.job('review')
        (self.current/'file3.txt').write_text('other')
        with self.assertRaises(backup.Blocked):
            self.job('approve',token)
        (self.src/'keep').unlink()
        (self.src/'new').unlink()
        with self.assertRaisesRegex(RuntimeError,'Empty source'):
            self.job('approve',token)
        self.assertEqual(len(list(self.current.iterdir())),3)

    def test_remote_disappearance_and_transport_errors(self):
        for code, reply, expected in [(42,b'MISSING 1\r\n',moves.SourceChanged),
                                      (255,b'',RuntimeError)]:
            error = subprocess.CalledProcessError(code,['ssh','EncodedCommand'],output=reply)
            with patch.object(subprocess,'run',side_effect=error) as ssh, self.assertRaises(expected) as caught:
                moves.windows_hashes('desk:/D:/photos',['a','file2.txt'])
            self.assertTrue(ssh.call_args.kwargs['capture_output'])
            self.assertNotIn('EncodedCommand',str(caught.exception))
            if code == 42:
                self.assertIn('file2.txt',str(caught.exception))
            else:
                self.assertNotIsInstance(caught.exception,moves.SourceChanged)

    def test_audit_inventory_changed_during_sftp_failure(self):
        with patch.object(reconcile,'source_hashes',side_effect=RuntimeError('read failed')):
            with self.assertRaises(moves.SourceChanged):
                reconcile.audit(lambda *a,**kw:'[]','desk:/D:/photos',self.current,{'keep':(4,'')},{'keep':(4,'')})

    def test_outcomes_are_distinct_and_concise(self):
        with (self.root/'.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.assertRaises(backup.Busy):
                self.job('sync')
        for error, code, label in [(backup.Busy(),75,'SKIPPED'),(backup.Blocked(),77,'BLOCKED'),
                                   (moves.SourceChanged(),76,'INCOMPLETE'),(OSError(),1,'FAILED')]:
            log = StringIO()
            with patch.object(backup,'main',side_effect=error), redirect_stderr(log):
                self.assertEqual(backup.execute('sync'),code)
            self.assertIn(label,log.getvalue())
            self.assertNotIn('Traceback',log.getvalue())
