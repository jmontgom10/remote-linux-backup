"""Keep scheduling policy independent of the full-audit data path."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import backup
import reconcile
import schedule
from settings import BASE, integrity_calendar

WEEKLY = 'Sun *-*-* 02:00:00'
POLICY = {'mode':'periodic', 'full_check_calendar':WEEKLY}


class Timers(TestCase):
    def test_duplicate_integrity_stops_settings_import(self):
        # Exercise the installer's import in a separate checkout. Never edit
        # the operator's private configuration to simulate a parsing error.
        with TemporaryDirectory() as folder:
            root = Path(folder)
            scripts = root/'scripts'
            scripts.mkdir()
            (scripts/'settings.py').write_bytes((BASE/'scripts/settings.py').read_bytes())
            config = root/'backup.toml'
            config.write_text('[integrity]\n[integrity]\n')
            result = subprocess.run([sys.executable, '-c', 'import settings'],
                                    cwd=scripts, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f'Invalid TOML in {config}', result.stderr)
            self.assertIn('integrity', result.stderr)
            self.assertIn('line 2', result.stderr)
            self.assertNotIn('Traceback', result.stderr)

    def test_legacy_integrity(self):
        self.assertIsNone(integrity_calendar({}))
        self.assertIsNone(integrity_calendar({'integrity':{'mode':'every_sync'}}))

    def test_reject_invalid_and_injected_checks(self):
        for policy in (True, {}, {'mode':'periodic'}, dict(POLICY, mode='weekly'),
                       dict(POLICY, full_check_calendar='bad time'),
                       dict(POLICY, full_check_calendar='daily\nUnit=other.service')):
            with self.subTest(policy=policy), self.assertRaises(SystemExit):
                schedule.render({'integrity':policy}, audit=True)

    def test_distinct_rendered_units(self):
        data = {'schedule':{'on_calendar':'hourly'}, 'integrity':POLICY}
        with TemporaryDirectory() as folder:
            path = Path(folder)
            for unit, expression in [('backup','hourly'),('backup-audit',WEEKLY)]:
                timer = path/(unit+'.timer')
                timer.write_text(schedule.render(data, audit=unit=='backup-audit'))
                self.assertIn('OnCalendar='+expression, timer.read_text().splitlines())
                self.assertTrue(schedule.owned(timer))
                timer.with_suffix('.service').write_text('[Service]\nExecStart=/bin/true\n')
                subprocess.run(['systemd-analyze','verify',timer],check=True)
                timer.write_text(timer.read_text()+'Alias=bad.timer\n')
                self.assertFalse(schedule.owned(timer))

    def test_preview_and_selected_units_in_isolated_checkout(self):
        # Only edit the disposable configuration created by run-tests.sh.
        self.assertEqual(BASE,Path(os.environ['TMPDIR']))
        config = BASE/'backup.toml'
        saved = config.read_text()
        def timers():
            return subprocess.check_output([sys.executable,'scripts/schedule.py','timers'],text=True).split()
        self.assertEqual(timers(),['backup.timer'])
        try:
            config.write_text(saved+f"\n[integrity]\nmode='periodic'\nfull_check_calendar='{WEEKLY}'\n")
            self.assertEqual(timers(),['backup.timer','backup-audit.timer'])
            preview = subprocess.check_output(['bash','scripts/start-sync','--schedule'],text=True)
            self.assertIn(WEEKLY,preview)
            self.assertIn(schedule.DEFAULT,preview)
        finally:
            config.write_text(saved)


class Integrity(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root/'src'
        self.src.mkdir()
        self.current = self.root/'current'
        self.current.mkdir()
        self.marker = self.root/'.verified'
        self.marker.write_text(backup.identity(str(self.src)))
        for p in (self.current,self.src):
            (p/'note').write_text('first')
            os.utime(p/'note',(1700000000,1700000000))

    def job(self, mode):
        with patch.object(reconcile,'CHECK_CALENDAR',WEEKLY):
            return backup.run(self.root,str(self.src),mode)

    def test_light_sync_defers_hidden_edit_and_audit_reports_without_repair(self):
        (self.src/'note').write_text('later')
        os.utime(self.src/'note',(1700000000,1700000000))
        with patch.object(reconcile,'source_hashes',side_effect=AssertionError):
            self.job('sync')
        self.assertEqual(self.job('audit'),1)
        self.assertEqual((self.current/'note').read_text(),'first')
        self.assertEqual(self.marker.read_text(),backup.identity(str(self.src)))
        self.assertFalse(list((self.root/'history').iterdir()))

    def test_matching_audit_does_not_create_history(self):
        self.assertEqual(self.job('audit'),0)
        self.assertFalse((self.root/'history').exists())

    def test_audit_counts_both_missing_and_extra_paths(self):
        (self.src/'note').rename(self.src/'renamed')
        self.assertEqual(self.job('audit'),2)
        self.assertTrue((self.current/'note').exists())

    def test_light_sync_preserves_rename_reuse(self):
        inode = (self.current/'note').stat().st_ino
        (self.src/'note').rename(self.src/'new')
        self.job('sync')
        self.assertEqual((self.current/'new').stat().st_ino,inode)
        self.assertEqual(self.job('audit'),0)

    def test_light_sync_transfers_ordinary_edits(self):
        (self.src/'note').write_text('changed size')
        self.job('sync')
        self.assertEqual(self.job('audit'),0)
        self.assertEqual(next((self.root/'history').glob('*/note')).read_text(),'first')

    def test_audit_requires_verified_pair(self):
        self.marker.unlink()
        with self.assertRaisesRegex(RuntimeError,'Verify'):
            self.job('audit')

    def test_audit_read_error_preserves_marker(self):
        with patch.object(reconcile,'source_hashes',side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.job('audit')
        self.assertTrue(self.marker.is_file())
