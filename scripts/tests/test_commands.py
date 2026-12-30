"""Test actual Bash entry points with a recording service manager."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

from settings import BASE, ROOT, UUID


class Commands(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bin = Path(tmp.name)
        self.trace = self.bin/'calls'
        self.env = dict(os.environ,PATH=str(self.bin)+':/usr/bin:/bin',TRACE=str(self.trace),
                        UUID=UUID)
        # Every privileged request terminates at a stub. The fake inventory
        # fails deliberately if a supposedly read-only command reaches rclone.
        self.stub('sudo','echo "$*" >> "$TRACE"')
        self.stub('systemctl','if [[ $1 == show ]]; then echo "${STATUS:-0}"; else test "$1" = is-active && test "$BUSY" = yes; fi')
        self.stub('findmnt','echo "$UUID"')
        self.stub('rclone','echo "rclone $*" >> "$TRACE"; exit 9')
        self.stub('ssh','exit 9')

    def stub(self,name,body):
        path = self.bin/name
        path.write_text('#!/bin/bash\n'+body+'\n')
        path.chmod(0o700)

    def invoke(self,name,*args,success=True):
        self.trace.write_text('')
        result = subprocess.run(['bash',str(BASE/'scripts'/name),*args],cwd=self.bin,
                                env=self.env,capture_output=True,text=True,timeout=15)
        calls = self.trace.read_text().splitlines()
        self.assertEqual(result.returncode==0,success,(result.stdout,result.stderr,calls))
        return calls

    def test_baseline_queues_copy_only(self):
        self.assertEqual(self.invoke('start-backup'),['-n systemctl start --no-block backup-baseline.service'])

    def test_verify_queues_comparison_only(self):
        self.assertEqual(self.invoke('start-backup','--verify'),['-n systemctl start --no-block backup-verify.service'])

    def test_stop_backup_leaves_sync_alone(self):
        self.assertEqual(self.invoke('stop-backup'),['-n systemctl stop backup-baseline.service backup-verify.service'])

    def test_stop_sync_disarms_before_stopping_worker(self):
        self.assertEqual(self.invoke('stop-sync'),['-n systemctl disable --now backup.timer backup-audit.timer',
                                                 '-n systemctl stop backup.service backup-audit.service'])

    def test_busy_prevents_new_jobs(self):
        self.env['BUSY']='yes'
        for cmd in ('start-backup','start-sync'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.invoke(cmd,success=False),[])

    def test_extra_baseline_arguments_are_rejected(self):
        self.assertEqual(self.invoke('start-backup','--verify','unexpected',success=False),[])

    def test_schedule_preview_needs_no_verification_or_privileges(self):
        self.assertEqual(self.invoke('start-sync','--schedule'),[])

    def test_unverified_pair_cannot_start_timer_or_once(self):
        for args in ([],['--once'],['--check-once']):
            with self.subTest(args=args):
                self.assertEqual(self.invoke('start-sync',*args,success=False),[])

    def test_verified_once_does_not_change_timer(self):
        # Use the runner's private checkout only. This test must never write
        # a verification marker into a user's configured backup directory.
        self.assertEqual(ROOT,BASE/'disk/mirrors')
        dest = ROOT/'notes'
        (dest/'current').mkdir(parents=True)
        marker = dest/'.verified'
        marker.write_text(json.dumps(['desktop.example.org','backup-reader','desk:/D:/Test/notes']))
        try:
            self.assertEqual(self.invoke('start-sync','--once'),['-n systemctl start backup.service'])
            self.assertEqual(self.invoke('start-sync','--check-once'),['-n systemctl start backup-audit.service'])
            for status in ('75','76','77'):
                self.env['STATUS'] = status
                self.invoke('start-sync','--once',success=False)
            token = '1-'+'a'*64
            self.assertEqual(self.invoke('start-sync','--approve-deletions','all',success=False),[])
            if os.geteuid() != 0:
                calls = self.invoke('start-sync','--approve-deletions',token)
                self.assertEqual(len(calls),1)
                self.assertIn('systemd-run --unit=backup-approval',calls[0])
                self.assertTrue(calls[0].endswith('guard.py approve '+token))
        finally:
            marker.unlink()
            (dest/'current').rmdir()
            dest.rmdir()

    def test_worker_preflights_all_pairs_before_first_sync(self):
        # Make a second, unverified pair. The first pair is ready but must
        # never reach inventory, because the configuration is checked as a set.
        self.assertEqual(ROOT,BASE/'disk/mirrors')
        config = BASE/'backup.toml'
        original = config.read_text()
        dest = ROOT/'notes'
        (dest/'current').mkdir(parents=True)
        marker = dest/'.verified'
        marker.write_text(json.dumps(['desktop.example.org','backup-reader','desk:/D:/Test/notes']))
        try:
            config.write_text(original.replace('enabled = false','enabled = true'))
            result = subprocess.run([sys.executable,str(BASE/'scripts/backup.py'),'sync'],
                                    env=self.env,text=True,capture_output=True,timeout=15)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('photos first',result.stderr)
            self.assertFalse(self.trace.exists())
        finally:
            config.write_text(original)
            marker.unlink()
            (dest/'current').rmdir()
            dest.rmdir()
