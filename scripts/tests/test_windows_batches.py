"""Exercise the SSH protocol without accessing production files or services."""
import base64
import json
import subprocess
import sys
from unittest import TestCase
from unittest.mock import patch

import checkpoints
import dashboard
import moves
import telemetry


def reply(count):
    """Construct indexed records like the fixed Windows metadata reader."""
    data = ''.join(f'{i} {i:064X}\r\n' for i in range(count))
    return subprocess.CompletedProcess([],0,stdout=data.encode())


class WindowsBatches(TestCase):
    source = 'desk:/D:/test'

    def test_full_size_inventory_in_order_without_content_reads(self):
        names = [f'folder {i}/résumé [copy] {i}.txt' for i in range(29938)]
        seen = []
        def respond(cmd, *, input, timeout, **options):
            self.assertLessEqual(len(input),65536)
            self.assertTrue(input.endswith(b'\n'))
            self.assertEqual(input.count(b'\n'),1)
            group = json.loads(base64.b64decode(input))
            self.assertLessEqual(len(group),250)
            self.assertEqual(timeout,100)
            self.assertLess(len(cmd[-1]),8191)
            seen.extend(group)
            return reply(len(group))
        with patch.object(subprocess,'run',side_effect=respond) as ssh:
            result = moves.windows_query(self.source,names,checkpoints.CHANGE_SCRIPT)
        self.assertEqual(ssh.call_count,120)
        self.assertEqual(list(result),names)
        self.assertEqual(seen,[('D:/test/'+s).replace('/',chr(92)) for s in names])

    def test_escaping_and_byte_limit_can_split_before_file_limit(self):
        names = ['é'*150+str(n) for n in range(250)]
        groups = list(moves.batches(self.source,names))
        self.assertGreater(len(groups),1)
        self.assertEqual([n for group,_ in groups for n in group],names)
        self.assertTrue(all(len(payload)<=65536 for _,payload in groups))
        with self.assertRaises(ValueError):
            list(moves.batches(self.source,['é'*10000]))
        self.assertEqual(list(moves.batches(self.source,[])),[])

    def test_timeout_retries_only_failed_group(self):
        responses = [reply(250),subprocess.TimeoutExpired('ssh',100),
                     subprocess.CalledProcessError(255,'ssh',stderr=b'Connection reset'),reply(1)]
        names = [str(n) for n in range(251)]
        with patch.object(subprocess,'run',side_effect=responses) as ssh, \
                patch.object(moves.time,'sleep') as wait:
            self.assertEqual(list(moves.windows_hashes(self.source,names)),names)
        inputs = [call.kwargs['input'] for call in ssh.call_args_list]
        self.assertNotEqual(inputs[0],inputs[1])
        self.assertEqual(inputs[1:],[inputs[1]]*3)
        self.assertEqual([c.args[0] for c in wait.call_args_list],[2,5])
        self.assertEqual(ssh.call_args.kwargs['timeout'],3610)

    def test_remote_watchdog_exhausts_attempts_without_partial_results(self):
        with patch.object(subprocess,'run',side_effect=subprocess.CalledProcessError(124,'secret')) as ssh, \
                patch.object(moves.time,'sleep'), self.assertRaisesRegex(RuntimeError,'3 attempts') as error:
            moves.windows_query(self.source,['one'],checkpoints.CHANGE_SCRIPT)
        self.assertEqual(ssh.call_count,3)
        self.assertNotIn('secret',str(error.exception))
        script = base64.b64decode(ssh.call_args.args[0][-1].split()[-1]).decode('utf-16le')
        self.assertIn('ReadLine()',script)
        self.assertNotIn('ReadToEnd',script)
        self.assertIn('Start(90000)',script)

    def test_permanent_failures_and_missing_files_never_retry(self):
        for code,output,expected in [(255,b'',RuntimeError),(42,b'MISSING 0',moves.SourceChanged)]:
            error = subprocess.CalledProcessError(code,'ssh',output=output,stderr=b'Permission denied')
            with patch.object(subprocess,'run',side_effect=error) as ssh, self.assertRaises(expected):
                moves.windows_hashes(self.source,['file'])
            ssh.assert_called_once()

    def test_real_blocking_child_has_a_deadline(self):
        # No SSH is involved. The real subprocess timeout must stop and reap
        # this disposable child without waiting for its 30 second sleep.
        with self.assertRaisesRegex(TimeoutError,'deadline'):
            moves.query_batch([sys.executable,'-c','import time; time.sleep(30)'],b'x',[],.2)

    def test_stall_warning_survives_heartbeats_and_clears_on_progress(self):
        state = dict(mode='verify',start=0)
        with patch.object(telemetry,'_active',state),patch.object(telemetry,'save'), \
                patch.object(telemetry.time,'time',return_value=10) as clock:
            telemetry.stage('Windows metadata',250,500,0,'next',batch=2,batches=2,attempt=1)
            clock.return_value = 75
            telemetry.update(thermal='HOLD')
            telemetry.stage('Windows metadata',250,500,0,'next',batch=2,batches=2,attempt=2)
            self.assertIn('65s',telemetry.stalled(state,75))
            rows = dashboard.operation(dict(now=75,live=state))
            for i,token in enumerate(('50.0%','Windows metadata','250/500','2/2','next')):
                self.assertIn(token,rows[i])
                self.assertLessEqual(len(rows[i]),79)
            telemetry.stage('Windows metadata',500,500,0)
            self.assertIsNone(telemetry.stalled(state,75))
            telemetry.update(stage=None,phase='Full comparison',bytes=123)
            clock.return_value = 140
            telemetry.update(bytes=123)
            self.assertTrue(telemetry.stalled(state,140))
            telemetry.update(bytes=124)
            self.assertIsNone(telemetry.stalled(state,140))
