"""Policy tests with fake inventories, fault injection and a temporary mirror."""
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import backup
import guard
import moves


class Sandbox(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.current = self.root / 'current'
        self.current.mkdir()
        self.src = 'desk:/D:/Test'
        self.marker = self.root / '.verified'
        self.marker.write_text(backup.identity(self.src))


class Configuration(Sandbox):
    def select(self, *entries):
        with patch.object(backup, 'ROOT', self.root), patch.object(backup, 'DATA', {'pair': entries}):
            return backup.pairs()

    def pair(self, name='notes', source=r'D:\My Files\Notes', enabled=True):
        return dict(destination=str(self.root/name), source=source, enabled=enabled)

    def test_only_enabled_pairs_in_configuration_order(self):
        result = self.select(self.pair('z'), self.pair('skip', enabled=False), self.pair('a'))
        self.assertEqual(result, [(self.root/n, 'desk:/D:/My Files/Notes') for n in ('z','a')])

    def test_relative_destination_under_missing_root(self):
        root = self.root/'future'
        pair = dict(self.pair(),destination='test-backup-data/photos')
        with patch.object(backup,'ROOT',root), patch.object(backup,'DATA',{'pair':[pair]}), \
                patch.object(backup,'drive'), patch.dict(os.environ):
            self.assertEqual(backup.pairs()[0][0],root/'test-backup-data/photos')
            with self.assertRaises(SystemExit) as result:
                backup.main('list')
            self.assertEqual(result.exception.code,0)
            self.assertFalse(root.exists())

    def test_relative_destinations_preserve_safety_checks(self):
        (self.root/'link').symlink_to(self.current)
        for name in ('', '.', '..', '../other', 'current/x', 'history', '.lock',
                     'link/x', 'nested/../escape', 'D:/photos', r'bad\path'):
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                self.select(dict(self.pair(),destination=name))
        with self.assertRaisesRegex(RuntimeError,'Overlapping'):
            self.select(self.pair('photos'),dict(self.pair(),destination='photos/trip'))

    def test_no_active_pairs(self):
        with self.assertRaisesRegex(RuntimeError, 'No enabled'):
            self.select(self.pair(enabled=False))

    def test_flag_requires_boolean(self):
        with self.assertRaises(RuntimeError):
            self.select(self.pair(enabled='false'))

    def test_reject_unsafe_sources(self):
        for source in ('D:/', 'relative', 'D:/x/../z', 'D:/a//b', 'D:/a./b', 'D:/a*b'):
            with self.subTest(source=source), self.assertRaises(RuntimeError):
                self.select(self.pair(source=source))

    def test_reject_reserved_or_escaping_destinations(self):
        (self.root/'redirect').symlink_to(self.current)
        for dest in ('current/x','history','.verified','../outside','redirect'):
            with self.subTest(dest=dest), self.assertRaises(RuntimeError):
                self.select(self.pair(dest))

    def test_overlapping_pairs_in_either_order(self):
        for a,b in [('a','a'), ('a','a/b'), ('a/b','a'), ('.','b')]:
            with self.subTest(a=a,b=b), self.assertRaisesRegex(RuntimeError,'Overlapping'):
                self.select(self.pair(a),self.pair(b))

    def test_different_login_or_host_invalidates_marker(self):
        for field in ('user','host'):
            with self.subTest(field=field), patch.dict(backup.REMOTE,{field:'other'}):
                with self.assertRaises(RuntimeError):
                    backup.ready(self.root,self.src)

    def test_changed_source_invalidates_marker(self):
        with self.assertRaises(RuntimeError):
            backup.ready(self.root,'desk:/D:/Other')

    def test_symbolic_marker_refused(self):
        saved = self.marker.rename(self.root/'saved')
        self.marker.symlink_to(saved)
        with self.assertRaises(RuntimeError):
            backup.ready(self.root,self.src)

    def test_ready_refuses_redirected_mirror(self):
        self.current.rmdir()
        self.current.symlink_to(self.root)
        with self.assertRaises(RuntimeError, msg='Readiness must reject a symlink before scheduling'):
            backup.ready(self.root,self.src)


class SyncPolicy(Sandbox):
    # Substitute the two inventory reads independently. We can exercise the
    # 100-file ceiling without manufacturing thousands of real files.
    def simulate(self, count, removed):
        existing = {str(i):(1,'') for i in range(count)}
        incoming = dict(list(existing.items())[removed:])
        with patch.object(backup,'files',side_effect=[incoming,existing]), patch.object(backup,'rc') as rc:
            backup.run(self.root,self.src,'sync')
            return rc.call_args.args

    def test_deletion_boundaries(self):
        for total,limit in [(2,1),(39,1),(40,2),(3000,100)]:
            with self.subTest(total=total):
                args = self.simulate(total,limit)
                self.assertIn('--delete-after',args)
                self.assertEqual(args[args.index('--max-delete')+1],str(limit))
                self.assertIn('--backup-dir',args)

    def test_over_budget_rejected_before_any_mutation(self):
        with patch.object(moves,'apply') as apply:
            for total,removed in [(39,2),(40,3),(3000,101)]:
                with self.subTest(total=total), self.assertRaisesRegex(RuntimeError,'Deletion limit'):
                    self.simulate(total,removed)
            apply.assert_not_called()

    def test_empty_sync_refused(self):
        with patch.object(backup,'files',return_value={}), patch.object(backup,'rc') as rc:
            with self.assertRaisesRegex(RuntimeError,'Empty source'):
                backup.run(self.root,self.src,'sync')
            rc.assert_not_called()

    def test_interrupted_verification_revokes_previous_success(self):
        (self.current/'a').write_bytes(b'x')
        with patch.dict(backup.REMOTE,track_moves=False), patch.object(backup,'files',return_value={'a':(1,'')}), patch.object(
                backup,'rc',side_effect=subprocess.CalledProcessError(1,'check')):
            with self.assertRaises(subprocess.CalledProcessError):
                backup.run(self.root,self.src,'verify')
        self.assertFalse(self.marker.exists())

    def test_sleep_during_listing_preserves_backup(self):
        kept = self.current/'kept'
        kept.write_text('original')
        with patch.object(backup,'files',side_effect=TimeoutError), patch.object(backup,'rc') as rc:
            with self.assertRaises(TimeoutError):
                backup.run(self.root,self.src,'copy')
            rc.assert_not_called()
        self.assertFalse(self.marker.exists())
        self.assertEqual(kept.read_text(),'original')

    def test_failed_sync_does_not_prune_history(self):
        with patch.object(backup,'files',return_value={'a':(1,'')}), patch.object(
                backup,'rc',side_effect=TimeoutError), patch.object(backup,'expire') as expire:
            with self.assertRaises(TimeoutError):
                backup.run(self.root,self.src,'sync')
            expire.assert_not_called()

    def test_retention_uses_later_time_and_ignores_unmanaged_entries(self):
        history = self.root/'history'
        history.mkdir()
        now = datetime(2026,2,1,tzinfo=timezone.utc).timestamp()
        for name,age in [('20260101T000000.000000Z',31),('20260102T000000.000000Z',30),
                         ('20250101T000000.000000Z',1),('personal',90)]:
            folder = history/name
            folder.mkdir()
            os.utime(folder,(now-age*86400,)*2)
        link = history/'20000101T000000.000000Z'
        link.symlink_to(self.current)
        with patch.object(backup.time,'time',return_value=now):
            backup.expire(history)
        self.assertEqual({p.name for p in history.iterdir()},
                         {'20260102T000000.000000Z','20250101T000000.000000Z','personal',link.name})
        self.assertTrue(self.current.is_dir())


class GuardTests(TestCase):
    def sample(self, temp, flags):
        with patch.object(guard,'PI',True), patch.object(Path,'read_text',return_value=str(temp)), \
                patch.object(guard,'output',return_value='throttled='+hex(flags)):
            return guard.sensors(False)

    def test_historical_flags_only(self):
        self.assertAlmostEqual(self.sample(74999,0x70000)[0],74.999)

    def test_each_current_fault_stops(self):
        for flag in (1,2,4,8):
            with self.subTest(flag=flag), self.assertRaises(SystemExit):
                self.sample(51000,0x70000|flag)

    def test_temperature_cutoff_and_invalid_reading(self):
        for temp in (-1,0,75000,81000):
            with self.subTest(temp=temp), self.assertRaises(SystemExit):
                self.sample(temp,0)

    def test_no_pi_tools_when_disabled(self):
        with patch.object(guard,'PI',False),patch.object(guard,'output') as call:
            self.assertEqual(guard.sensors(True),(None,None))
            call.assert_not_called()

    def test_wrong_extra_drive_blocks_run(self):
        devices = [dict(mount='/a',uuid='a'),dict(mount='/b',uuid='b')]
        with patch.object(guard,'PI',False),patch.object(guard,'DEVICES',devices), \
                patch.object(guard,'output',side_effect=['a','18 8:1','wrong']):
            with self.assertRaisesRegex(SystemExit,'Wrong drive at /b'):
                guard.devices()

    def test_kernel_examples(self):
        for line in ('usb 1-1: USB disconnect', 'EXT4-fs error', 'Buffer I/O error',
                     'Undervoltage detected!', 'reset high-speed USB device'):
            self.assertRegex(line,guard.fault)
        self.assertNotRegex('Voltage normalised',guard.fault)
