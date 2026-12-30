"""Exercise the scheduled baseline and retry path without touching systemd."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import backup
import dashboard
import guard


class Recovery(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        for name in ('WAIT','HOLD'):
            stub = patch.object(guard,name,self.base/name)
            stub.start()
            self.addCleanup(stub.stop)

    def test_timer_selects_automatic_mode_only_when_active(self):
        with patch.object(guard,'timer_active',return_value=True):
            self.assertEqual(guard.worker_args(['sync']),['scheduled'])
            self.assertEqual(guard.worker_args(['audit']),['scheduled-audit'])
            self.assertEqual(guard.worker_args(['copy']),['copy'])
        with patch.object(guard,'timer_active',return_value=False):
            self.assertEqual(guard.worker_args(['sync']),['sync'])

    def test_timer_initializes_only_pending_then_syncs_ready(self):
        src = self.base/'windows'
        src.mkdir()
        (src/'file').write_text('original')
        ready = self.base/'existing',str(src)
        pending = self.base/'pending',str(src)
        backup.initialize([ready])
        with patch.object(backup,'run',wraps=backup.run) as worker:
            backup.scheduled([ready,pending])
        self.assertEqual([call.args for call in worker.call_args_list],
                         [(*pending,'copy'),(*pending,'verify'),(*ready,'sync')])
        self.assertFalse(backup.pending_pairs([ready,pending]))
        self.assertFalse((pending[0]/'.initializing').exists())

    def test_failed_verification_prevents_all_deletions(self):
        first = self.base/'first','src1'
        second = self.base/'second','src2'
        (first[0]/'current').mkdir(parents=True)
        (first[0]/'.verified').write_text(backup.identity(first[1]))
        with patch.object(backup,'run',side_effect=[None,TimeoutError]) as worker:
            with self.assertRaises(TimeoutError):
                backup.scheduled([first,second])
        self.assertEqual([c.args for c in worker.call_args_list],
                         [(*second,'copy'),(*second,'verify')])

    def test_interrupted_source_cannot_be_swapped(self):
        root = self.base/'mirror'
        root.mkdir()
        with patch.object(backup,'files',side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                backup.scheduled([(root,'first')])
        self.assertTrue(backup.needs_initialization(root,'first'))
        with self.assertRaisesRegex(RuntimeError,'identity mismatch'):
            backup.scheduled([(root,'different')])

    def test_bounded_retry_and_protected_operations(self):
        self.assertEqual([guard.retry_delay('scheduled',1,True,i) for i in range(4)],
                         [60,300,900,None])
        for mode in ('copy','verify','initialize'):
            self.assertEqual(guard.retry_delay(mode,1,True,0),60)
        for mode in ('approve','audit','review','scheduled-audit','sync'):
            self.assertIsNone(guard.retry_delay(mode,1,True,0))
        for status in (0,75,76,77,-15):
            self.assertIsNone(guard.retry_delay('scheduled',status,True,0))
        self.assertIsNone(guard.retry_delay('scheduled',1,False,0))

    def supervise(self, attempts, active=True):
        # Real subprocesses, selector, EOF, exit codes and retry transitions.
        # Substitute a sleeping kernel monitor and zero-second waits. The
        # live NAS and actual system manager are never contacted.
        start = subprocess.Popen
        children = []
        def launch(command, **kwargs):
            if command[0]=='journalctl':
                cmd = [sys.executable,'-c','import time; time.sleep(30)']
            else:
                message,status = attempts.pop(0)
                cmd = [sys.executable,'-c','import sys; print(sys.argv[1]); sys.exit(int(sys.argv[2]))',
                       message,str(status)]
            child = start(cmd,**kwargs)
            children.append(child)
            return child
        try:
            with patch.object(guard.subprocess,'Popen',side_effect=launch), \
                    patch.object(guard,'timer_active',return_value=active), \
                    patch.object(guard,'devices',return_value=['mounted']), \
                    patch.object(guard,'sensors'),patch.object(guard,'RETRY_DELAYS',(0,0,0)), \
                    patch.dict(os.environ):
                return guard.supervise(['scheduled'])
        finally:
            for child in children:
                if child.poll() is None:
                    child.terminate()
                child.wait()
                child.stdout.close()

    def test_transient_failure_recovers_and_clears_countdown(self):
        attempts = [('ERROR: read tcp: connection reset by peer',1),('completed',0)]
        self.assertEqual(self.supervise(attempts),0)
        self.assertFalse(attempts)
        self.assertFalse(guard.WAIT.exists())
        self.assertFalse(guard.HOLD.exists())

    def test_exhaustion_defers_to_a_future_tick(self):
        attempts = [('dial tcp: i/o timeout',1)]*4
        self.assertEqual(self.supervise(attempts),78)
        self.assertFalse(attempts)
        self.assertFalse(guard.HOLD.exists())

    def test_stopped_timer_cancels_pending_restart(self):
        with self.assertRaisesRegex(SystemExit,'Schedule stopped'):
            self.supervise([('dial tcp: connection refused',1)],active=False)
        self.assertFalse(guard.WAIT.exists())

    def test_safety_failure_latches_across_ticks(self):
        with self.assertRaisesRegex(SystemExit,'permission denied'):
            self.supervise([('ERROR: permission denied',1)])
        self.assertTrue(guard.HOLD.exists())
        with patch.object(guard,'guard') as worker:
            self.assertEqual(guard.supervise(['scheduled']),77)
            worker.assert_not_called()

    def test_hardware_fault_overrides_retry(self):
        with patch.object(guard,'guard',side_effect=SystemExit('USB devices changed')):
            with self.assertRaises(SystemExit):
                guard.supervise(['scheduled'])
        self.assertIn('USB',guard.HOLD.read_text())

    def test_dashboard_countdown_and_hold(self):
        rows = dashboard.operation(dict(live={},now=1000,retry=dict(mode='scheduled',attempt=2,deadline=1300)))
        self.assertIn('00:05:00',rows[0])
        self.assertIn('ON HOLD',dashboard.operation(dict(live={},hold='fault'))[0])
