"""Automatic startup must retain the manual copy and verification safeguards."""
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import backup


class Initialization(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.pairs = []
        for name in ('first','second'):
            src = base/name
            src.mkdir()
            (src/'file').write_text(name)
            self.pairs.append((base/'mirror'/name,str(src)))

    def test_full_verification_and_retry_only_unfinished_pair(self):
        first,second = self.pairs
        real = backup.rc
        def interrupt(*args,**kw):
            if args[:2] == ('check',second[1]):
                self.assertIn('--download',args)
                raise TimeoutError('Windows asleep')
            return real(*args,**kw)
        with patch.object(backup,'rc',side_effect=interrupt), self.assertRaises(TimeoutError):
            backup.initialize(self.pairs)
        backup.ready(*first)
        self.assertFalse((second[0]/'.verified').exists())
        with patch.object(backup,'run',wraps=backup.run) as run:
            backup.initialize(self.pairs)
            self.assertEqual([c.args for c in run.call_args_list],
                             [(*second,'copy'),(*second,'verify')])
            backup.initialize(self.pairs)
            self.assertEqual(run.call_count,2)
        self.assertEqual(backup.pending_pairs(self.pairs),[])

    def test_conflicting_later_marker_prevents_all_writes(self):
        first,second = self.pairs
        root = second[0]
        (root/'current').mkdir(parents=True)
        marker = root/'.verified'
        marker.write_text(backup.identity('another source'))
        with self.assertRaisesRegex(RuntimeError,'identity mismatch'):
            backup.initialize(self.pairs)
        self.assertFalse(first[0].exists())
        self.assertEqual(marker.read_text(),backup.identity('another source'))

    def test_copy_cannot_delete_extra_file_to_pass_verification(self):
        root,src = self.pairs[0]
        (root/'current').mkdir(parents=True)
        extra = root/'current/extra'
        extra.write_text('preserve')
        with self.assertRaises(subprocess.CalledProcessError):
            backup.initialize([(root,src)])
        self.assertEqual(extra.read_text(),'preserve')
        self.assertFalse((root/'.verified').exists())

    def test_failed_copy_never_reaches_verify_or_next_pair(self):
        with patch.object(backup,'run',side_effect=TimeoutError) as run, self.assertRaises(TimeoutError):
            backup.initialize(self.pairs)
        run.assert_called_once_with(*self.pairs[0],'copy')
        self.assertFalse(self.pairs[1][0].exists())
