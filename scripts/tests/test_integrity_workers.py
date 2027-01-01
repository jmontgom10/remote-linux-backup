"""Test worker framing and policy without authentication or real remote access."""
import base64
import json
import sys
from pathlib import Path
from unittest import TestCase, mock
import tomllib

from integrity.batching import batches, HASH_TARGET
from integrity.windows import Windows, exchange
from integrity import Changed
from storage_plan import parse

EXE = r'C:\tools\BackupHash.exe'
STAMP = '019DB1DED53E8000'*3+'0000000000000003'+'0'*24
DIGEST = 'AB'*32


class IntegrityWorkers(TestCase):
    def setUp(self):
        self.raw = tomllib.loads(Path('doc/v2/backup.example.toml').read_text())
        self.policy = self.raw['integrity']
        self.policy.update(source_hash_method='windows',windows_helper=EXE,hash_workers=2)
        self.worker = Windows(self.raw['remote'],'D:/photos',self.policy)

    def test_policy(self):
        self.assertEqual(parse(self.raw).data['integrity']['hash_workers'],2)
        for key,value in [('hash_workers',True),('hash_workers',5),('source_change_retries',4),
                          ('source_change_delay_seconds',0),('source_hash_method','auto'),
                          ('windows_helper',EXE+' & echo bad')]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                parse(dict(self.raw,integrity=dict(self.policy,**{key:value})))
        self.raw['integrity'] = {}
        self.assertEqual(parse(self.raw).data['integrity']['source_hash_method'],'powershell')
        self.raw['remote']['track_moves'] = False
        self.assertEqual(parse(self.raw).data['integrity']['source_hash_method'],'sftp')
        self.raw['integrity']['source_hash_method'] = 'powershell'
        self.assertEqual(parse(self.raw).data['integrity']['source_hash_method'],'powershell')

    def test_batch_boundaries(self):
        sizes = {str(i):1 for i in range(251)}
        for hashing,expected in [(False,[250,1]),(True,[100,100,51])]:
            self.assertEqual([len(g) for g,_ in batches('D:/x',sizes,hashing)],expected)
        sizes = dict(a=0,b=HASH_TARGET,c=HASH_TARGET+1,d=1)
        self.assertEqual([g for g,_ in batches('D:/x',sizes,True)],[['a','b'],['c'],['d']])
        long = {'猫'*200+str(i):1 for i in range(100)}
        groups = list(batches('D:/x',long,False))
        self.assertGreater(len(groups),1)
        self.assertTrue(all(len(line)<=65536 for _,line in groups))
        with self.assertRaises(ValueError):
            list(batches('D:/x',{'a'*65536:1},False))

    def test_data_only(self):
        name = "猫 & $(echo 'x') [1].txt"
        payload = next(batches('D:/x',{name:0},True))[1]
        self.assertEqual(json.loads(base64.b64decode(payload)),['D:\\x\\'+name])
        for method in ('windows','powershell'):
            self.worker.method = method
            cmd,header = self.worker.command('hash')
            self.assertNotIn(name,cmd[-1])
            self.assertEqual(bool(header),method=='powershell')
        for path in ('../x','C:/x','foo:bar','CON','a//b','a\nb','bad.','x\\y'):
            with self.assertRaises(ValueError):
                list(batches('D:/x',{path:0},True))

    def test_indexed_events(self):
        events = []
        self.worker.progress = lambda *args:events.append(args)
        def send(cmd,payload,timeout,receive):
            receive('P 1 2')
            receive(f'H 1 {STAMP} {STAMP} {DIGEST}')
            receive('E 0 locked')
        with mock.patch('integrity.windows.exchange',send):
            records = self.worker.query({'a':1,'b':3},True)
        self.assertEqual(events,[('b',2)])
        self.assertIsInstance(records['a'],Changed)
        self.assertEqual(records['b'].digest,bytes.fromhex(DIGEST))
        self.assertEqual(records['b'].stamp.modified,0)

    def test_bad_replies(self):
        good = f'H 0 {STAMP} {STAMP} {DIGEST}'
        for lines in ([],[good,good],[good[:-1]],['E 1 missing'],['E 0 denied'],
                      ['P 0 5',good],['M 0 '+STAMP],['H 0 X X '+DIGEST]):
            with mock.patch('integrity.windows.exchange',
                            side_effect=lambda *args:[args[-1](line) for line in lines]):
                with self.assertRaises(ValueError):
                    self.worker.query({'a':3},True)

    def test_retry_deadline_only(self):
        with mock.patch('integrity.windows.exchange',side_effect=TimeoutError) as run, \
                mock.patch('integrity.windows.time.sleep') as sleep:
            with self.assertRaises(TimeoutError):
                self.worker.query({'a':3})
            self.assertEqual(run.call_count,3)
            self.assertEqual(sleep.call_args_list,[mock.call(2),mock.call(5)])
        with mock.patch('integrity.windows.exchange',side_effect=RuntimeError) as run:
            with self.assertRaises(RuntimeError):
                self.worker.query({'a':3})
            run.assert_called_once()

    def test_real_process_deadline_and_streaming(self):
        lines = []
        exchange([sys.executable,'-c','print(input())'],b'hello\n',3,lines.append)
        self.assertEqual(lines,['hello'])
        with self.assertRaises(TimeoutError):
            exchange([sys.executable,'-c','import time;time.sleep(10)'],b'x\n',0.1,lines.append)
