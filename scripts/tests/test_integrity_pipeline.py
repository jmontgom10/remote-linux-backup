"""Source stability, actual local reads, SFTP framing and format interoperability."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import subprocess
import tempfile
from unittest import TestCase, mock

import catalog
from catalog import migrations, schema
from integrity import Changed, Mismatch, Reference, Stamp, SFTP, revalidate, verify

POLICY = dict(source_change_retries=1,source_change_delay_seconds=30)


class Memory:
    """Supply independently controlled source bytes for race tests."""
    def __init__(self, content):
        self.content = content

    def query(self, sizes, hashing=False):
        rows = {}
        for name in sizes:
            data = self.content[name]
            stamp = Stamp(len(data),1,2,3,'disk:file')
            rows[name] = Reference(stamp,sha256(data).digest(),'SOURCE_WINDOWS') if hashing else stamp
        return rows


class IntegrityPipeline(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.source = Memory({'a':b'abc','b':b'','c':bytes(range(256))*2048})
        self.sizes = {n:len(v) for n,v in self.source.content.items()}

    def stage(self,name,ref):
        """Model a private closed download, never a live backup path."""
        path = self.base/name
        path.write_bytes(self.source.content[name])
        return path

    def test_empty_binary_and_known_answer(self):
        completed,deferred = verify(self.source,self.sizes,self.stage,POLICY,pi=False)
        self.assertFalse(deferred)
        self.assertEqual(completed['a'].observed.hex(),
                         'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad')
        self.assertEqual(completed['b'].observed,sha256(b'').digest())
        self.assertEqual(completed['c'].observed,sha256(self.source.content['c']).digest())
        revalidate(self.source,completed)
        (self.base/'a').write_bytes(b'xyz')
        with self.assertRaises(Mismatch):
            revalidate(self.source,completed)

    def test_stable_same_size_mismatch_preserves_evidence(self):
        def corrupt(name,ref):
            path = self.stage(name,ref)
            path.write_bytes(b'bad')
            return path
        with self.assertRaises(Mismatch):
            verify(self.source,{'a':3},corrupt,POLICY,pi=False)
        self.assertEqual((self.base/'a').read_bytes(),b'bad')

    def test_changes_before_and_after_transfer(self):
        for when in (2,3,4):
            provider = mock.Mock()
            replies = [self.source.query({'a':3},i==2) for i in range(1,5)]
            replies[when-1] = {'a':Changed('changed')}
            provider.query.side_effect = replies
            completed,deferred = verify(provider,{'a':3},self.stage,
                                        dict(POLICY,source_change_retries=0),pi=False)
            self.assertFalse(completed)
            self.assertIn('a',deferred)

    def test_locked_file_does_not_block_others(self):
        order = []
        def locked(name,ref):
            order.append(name)
            if name=='a' and len(order)==1:
                raise Changed('locked')
            return self.stage(name,ref)
        completed,deferred = verify(self.source,{'a':3,'b':0},locked,POLICY,pi=False,sleep=order.append)
        self.assertEqual(order,['a','b',30,'a'])
        self.assertEqual(len(completed),2)
        self.assertFalse(deferred)

    def test_recheck_before_publication(self):
        completed,_ = verify(self.source,self.sizes,self.stage,POLICY,pi=False)
        self.source.content['a'] += b'1'
        with self.assertRaises(Changed):
            revalidate(self.source,completed)

    def test_pi_uses_single_adaptive_controller(self):
        import adaptive
        with mock.patch.object(adaptive,'Verification') as controller:
            controller.return_value.digest.side_effect = lambda p,r:sha256(p.read_bytes()).hexdigest()
            verify(self.source,self.sizes,self.stage,POLICY,pi=True)
            controller.assert_called_once_with()
            self.assertEqual(controller.return_value.digest.call_count,3)

    def test_real_rclone_separate_read(self):
        """Use local rclone with the same arguments as a shell-disabled SFTP remote."""
        directory = self.base/'source'
        directory.mkdir()
        for n,data in self.source.content.items():
            (directory/n).write_bytes(data)
        calls = []
        def run(*args,capture):
            calls.append(args)
            cmd = [str(directory) if a=='desk:/D:/photos' else a for a in args]
            return subprocess.check_output(['rclone','--config','/dev/null',*cmd],text=True)
        provider = SFTP('desk:/D:/photos',run)
        completed,deferred = verify(provider,self.sizes,self.stage,POLICY,pi=False)
        self.assertFalse(deferred)
        self.assertEqual(completed['a'].reference.provenance,'SOURCE_SFTP')
        self.assertEqual(sum('--download' in args for args in calls),1)

    def test_sftp_incomplete_response(self):
        run = mock.Mock(side_effect=['[{"Path":"a","Size":3,"ModTime":"2026-01-01T00:00:00Z"}]',''])
        with self.assertRaises(ValueError):
            SFTP('desk:/D:/photos',run).query({'a':3},True)

    def test_publish_direct_windows_provenance(self):
        evidence,_ = verify(self.source,{'a':3},self.stage,POLICY,pi=False)
        root = self.base/'new'
        root.mkdir()
        binding = catalog.Binding('id','test','primary','desk','user','D:/photos','hdd','uuid',str(root))
        catalog.create(binding)
        with catalog.connect(binding) as db:
            catalog.generations.begin(db,'g','baseline',bytes(32),bytes(32),False)
            with catalog.generations.publish(db,'g'):
                evidence['a'].accept(db,'g','v',123)
                catalog.records.place(db,'g','p','v','a')
                catalog.records.observe(db,'p','baseline',evidence['a'].observed,evidence['a'].local)
            self.assertEqual(db.execute('SELECT provenance FROM versions').fetchone()[0],'SOURCE_WINDOWS')

    def test_format_one_upgrade_preserves_existing_records(self):
        """Simulate a real format 1 catalog with references, retaining its rollback copy."""
        path = self.base/'original'
        path.touch(mode=0o600)
        with closing(migrations._connect(path)) as db:
            db.executescript(schema.FORMAT_ONE)
            db.execute(f'PRAGMA application_id={schema.APP_ID}')
            db.execute('PRAGMA user_version=1')
            db.execute("INSERT INTO catalog VALUES(1,'c','p','n','primary','h','u','src','d','uuid','root',NULL,1)")
            catalog.generations.begin(db,'g','baseline',bytes(32),bytes(32),False)
            with catalog.generations.publish(db,'g'):
                catalog.records.accept(db,'g','v',3,bytes(32),'SOURCE_POWERSHELL',1)
                catalog.records.place(db,'g','p','v','a')
                catalog.records.observe(db,'p','baseline',bytes(32),(1,2,3,4,5))
            old = catalog.generations.manifest(db)
            migrations.upgrade_one(db,self.base/'snapshot')
            catalog.check(db)
            self.assertEqual(db.execute('PRAGMA foreign_keys').fetchone()[0],1)
            self.assertEqual(catalog.generations.manifest(db),old)
        with closing(migrations._connect(self.base/'snapshot',True)) as saved:
            catalog.check(saved,1)
            self.assertEqual(catalog.generations.manifest(saved),old)
