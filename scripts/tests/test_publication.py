"""Exercise actual Linux renames, fsync and SQLite recovery inside temporary pairs."""
from hashlib import sha256
import os
from pathlib import Path
import signal
from tempfile import TemporaryDirectory
import tomllib
from unittest import TestCase
from unittest.mock import patch

import catalog
from engine import recovery, staging
from integrity import Reference, Stamp, Mismatch
from storage_plan import parse


class Source:
    """Simulate Windows metadata and independent reads without network access."""
    def __init__(self):
        self.data = {'album/a':b'first'}
        self.revision = 1
        self.downloads = []

    def stamp(self,name):
        data = self.data[name]
        return Stamp(len(data),self.revision,0,self.revision,sha256(data).hexdigest()[:24])

    def scan(self):
        return {n:self.stamp(n) for n in self.data},{'album'}

    def query(self,sizes,hashing=False):
        if hashing:
            return {n:Reference(self.stamp(n),sha256(self.data[n]).digest(),'SOURCE_WINDOWS')
                    for n in sizes}
        return {n:self.stamp(n) for n in sizes}

    def transfer(self,name,stream):
        self.downloads.append(name)
        stream.write(self.data[name])


class PublicationFixture(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.hold = self.base/'hold'
        self.enterContext(patch.object(recovery,'HOLD',self.hold))
        # Substitute only the physical mount/credential discovery and the
        # location of the hold. Real disk, thermal policy selection and
        # transaction code run normally inside this private checkout.
        self.enterContext(patch.object(recovery,'preflight',return_value={'test':1}))
        self.fresh('pair')

    def fresh(self,name):
        self.root = self.base/'storage'/name
        self.root.mkdir(parents=True)
        self.a = self.root/'current/album/a'
        self.raw = tomllib.loads(Path('doc/v2/backup.example.toml').read_text())
        self.raw['storage'] = self.raw['storage'][:1]
        device = self.raw['storage'][0]
        device.update(root=str(self.root.parent),mount=str(self.base),minimum_free_gib=0)
        self.spec = dict(name='photos',source='D:/photos',destination=str(self.root),enabled=True)
        self.raw['pair'] = [self.spec]
        self.raw['monitor']['raspberry_pi'] = False
        self.config = parse(self.raw)
        remote = self.raw['remote']
        self.binding = catalog.Binding('pair','photos','primary',remote['host'],remote['user'],
                                       'D:/photos',device['name'],device['uuid'],str(self.root))
        catalog.create(self.binding)
        self.source = Source()

    def job(self,event=lambda point:None,transfer=None):
        return recovery.Job(self.config,self.spec,self.binding,self.source.scan,self.source,
                            transfer or self.source.transfer,event)

    def replace(self):
        self.job().run()
        self.source.data['album/a'] = b'other'
        self.source.revision += 1
        self.source.downloads.clear()

    def check_result(self):
        """The old version exists exactly once. Replaying again does no work."""
        self.assertEqual(self.a.read_bytes(),b'other')
        history = list((self.root/'history').glob('*/album/a'))
        self.assertEqual([p.read_bytes() for p in history],[b'first'])
        self.assertFalse(list((self.root/'.backup/staging').iterdir()))
        with catalog.connect(self.binding,readonly=True) as db:
            catalog.check(db)
            catalog.generations.clear(db)
            self.assertEqual(db.execute('SELECT count(*) FROM versions').fetchone()[0],2)
            self.assertEqual(db.execute("SELECT expires_at-archived_at FROM paths WHERE location='history'").fetchone()[0],30*86400)
            self.assertEqual(catalog.generations.head(db)['manifest_digest'],catalog.generations.manifest(db))
        self.assertIsNone(self.job().run())

    def kill_at(self,boundary):
        """A real SIGKILL in a dedicated child bypasses exception cleanup."""
        def crash(point):
            if point==boundary:
                os.kill(os.getpid(),signal.SIGKILL)

        def download(name,stream):
            stream.write(self.source.data[name][:2])
            stream.flush()
            crash('partial')
            stream.write(self.source.data[name][2:])

        pid = os.fork()
        if not pid:
            try:
                self.job(crash,download).run()
            finally:
                os._exit(4)
        self.assertEqual(os.waitpid(pid,0)[1],signal.SIGKILL,boundary)


class Publication(PublicationFixture):
    def test_forced_death_at_publication_boundaries(self):
        for step in ('intent','partial','staged','verified','before_publish','after_publish',
                     'during_archive','during_sql','after_sql','before_generation'):
            with self.subTest(step=step):
                self.fresh(step)
                self.replace()
                self.kill_at(step)
                self.assertIn(self.a.read_bytes(),(b'first',b'other'))
                self.assertIn(b'first',[p.read_bytes() for folder in ['current','history','.backup/staging']
                                       for p in (self.root/folder).rglob('*') if p.is_file()])
                self.job().run()
                self.assertEqual(len(self.source.downloads),int(step in ('intent','partial')))
                self.check_result()

    def test_no_exchange_interrupted_between_renames(self):
        self.replace()
        real = staging.rename
        def fallback(src,dst,exchange=False):
            return False if exchange else real(src,dst)
        with patch.object(staging,'rename',fallback):
            self.kill_at('archive_first')
            self.assertFalse(self.a.exists())
            self.job().run()
        self.check_result()

    def test_same_size_corrupt_transfer_cannot_publish(self):
        self.replace()
        with self.assertRaises(Mismatch):
            self.job(transfer=lambda n,out:out.write(b'wrong')).run()
        with self.assertRaises(Mismatch):
            self.job().run()
        self.assertEqual(self.a.read_bytes(),b'first')
        self.assertEqual(next((self.root/'.backup/staging').glob('*/candidate')).read_bytes(),b'wrong')

    def test_metadata_move_local_copy_and_empty_file(self):
        self.job().run()
        self.source.data['album/b'] = b'first'
        self.source.data['empty'] = b''
        self.source.revision += 1
        self.job().run()
        other = self.a.parent/'b'
        self.assertNotEqual(other.stat().st_ino,self.a.stat().st_ino)
        self.assertEqual(self.source.downloads,['album/a','empty'])
        inode = self.a.stat().st_ino
        self.source.data['album/c'] = self.source.data.pop('album/a')
        self.kill_at('after_move')
        self.job().run()
        self.assertEqual((self.a.parent/'c').stat().st_ino,inode)
        self.assertFalse(self.a.exists())
        self.assertIsNone(self.job().run())

    def test_swap_recovery(self):
        for step in ('parked','after_move','during_sql'):
            with self.subTest(step=step):
                self.fresh(step)
                self.source.data['album/b'] = b'other'
                self.job().run()
                self.source.data.update({'album/a':b'other','album/b':b'first'})
                self.source.downloads.clear()
                self.kill_at(step)
                self.job().run()
                self.assertEqual(self.a.read_bytes(),b'other')
                self.assertEqual((self.a.parent/'b').read_bytes(),b'first')
                self.assertEqual(self.source.downloads,[])
                self.assertIsNone(self.job().run())

    def test_reuse_completed_files_on_later_transfer_failure(self):
        # Force a commit between the two downloads even on a grouped HDD.
        self.config.data['pipeline']['staging_files'] = 1
        self.source.data['b'] = b'hello'
        def broken(name,output):
            if name=='b':
                raise ConnectionError()
            self.source.transfer(name,output)
        with self.assertRaises(ConnectionError):
            self.job(transfer=broken).run()
        self.assertEqual(self.a.read_bytes(),b'first')
        self.job().run()
        self.assertEqual(self.source.downloads,['album/a','b'])

    def test_hold_before_start_and_mid_job(self):
        self.hold.write_text('hardware trip')
        with self.assertRaisesRegex(catalog.CatalogError,'Safety hold'):
            self.job().run()
        self.assertFalse((self.root/'current').exists())
        self.hold.unlink()
        self.replace()
        def trip(point):
            if point=='before_publish':
                self.hold.write_text('hardware trip')
        with self.assertRaisesRegex(catalog.CatalogError,'Safety hold'):
            self.job(trip).run()
        self.assertEqual(self.hold.read_text(),'hardware trip')
        self.assertEqual(self.a.read_bytes(),b'first')

    def test_changed_source_and_policy_block_restart(self):
        self.replace()
        self.kill_at('verified')
        self.source.revision += 1
        with self.assertRaisesRegex(catalog.CatalogError,'plan changed'):
            self.job().run()
        self.source.revision -= 1
        self.config.data['retention']['days'] = 1
        with self.assertRaisesRegex(catalog.CatalogError,'plan changed'):
            self.job().run()
        self.assertEqual(self.a.read_bytes(),b'first')

    def test_missing_predecessor_blocks_recovery(self):
        self.replace()
        self.kill_at('after_publish')
        saved = next((self.root/'.backup/staging').glob('*/candidate'))
        saved.rename(self.base/'evidence')
        with self.assertRaises(catalog.CatalogError):
            self.job().run()
        self.assertEqual((self.base/'evidence').read_bytes(),b'first')

    def test_wrong_disk_and_insufficient_capacity(self):
        with patch.object(recovery,'capacity',side_effect=ValueError('reserve')):
            with self.assertRaisesRegex(ValueError,'reserve'):
                self.job().run()
        job = self.job()
        with patch.object(recovery,'mount_identity',return_value=('new',0,0)):
            with self.assertRaisesRegex(catalog.CatalogError,'Storage changed'):
                job.run()
        self.assertFalse(self.a.exists())

    def test_no_clobber_and_symlink(self):
        def collision(point):
            if point=='before_publish':
                self.a.write_bytes(b'private')
        with self.assertRaises((catalog.CatalogError,OSError)):
            self.job(collision).run()
        self.assertEqual(self.a.read_bytes(),b'private')
        self.fresh('redirect')
        (self.root/'current').symlink_to(self.base,target_is_directory=True)
        with self.assertRaises(ValueError):
            self.job().run()

    def test_deletion_is_out_of_scope(self):
        self.job().run()
        self.source.data = {'other':b'abc'}
        with self.assertRaisesRegex(catalog.CatalogError,'Deletion'):
            self.job().run()
        self.assertEqual(self.a.read_bytes(),b'first')

    def test_first_publication_dies_after_rename(self):
        self.kill_at('after_publish')
        self.assertEqual(self.a.read_bytes(),b'first')
        self.job().run()
        self.assertFalse(self.source.downloads)
        self.assertIsNone(self.job().run())

    def test_changed_completed_file_stops_remaining_work(self):
        self.source.data['b'] = b'second'
        self.kill_at('after_sql')
        self.a.write_bytes(b'local edit')
        with self.assertRaisesRegex(catalog.CatalogError,'Stale completed'):
            self.job().run()
        self.assertFalse(self.source.downloads)
        self.assertFalse((self.root/'current/b').exists())

    def test_competing_writer_cannot_start(self):
        with recovery.locked(self.root.parent):
            with self.assertRaises(BlockingIOError):
                self.job().run()
        self.assertFalse(self.a.exists())

    def test_oversized_source_stops_before_publication(self):
        self.replace()
        with self.assertRaisesRegex(catalog.CatalogError,'Oversized'):
            self.job(transfer=lambda n,out:out.write(b'oversized')).run()
        self.assertEqual(self.a.read_bytes(),b'first')

    def test_changed_during_transfer_preserves_current(self):
        self.replace()
        def edit(name,stream):
            self.source.transfer(name,stream)
            self.source.revision += 1
        with self.assertRaisesRegex(catalog.CatalogError,'Source changed'):
            self.job(transfer=edit).run()
        self.assertEqual(self.a.read_bytes(),b'first')

    def test_history_collision_cannot_overwrite(self):
        self.replace()
        self.kill_at('verified')
        with catalog.connect(self.binding,readonly=True) as db:
            generation = next(catalog.operations.unfinished(db))['generation_id']
        destination = self.root/'history'/generation/'album/a'
        destination.write_bytes(b'preserve')
        with self.assertRaisesRegex(catalog.CatalogError,'archive'):
            self.job().run()
        self.assertEqual(self.a.read_bytes(),b'first')
        self.assertEqual(destination.read_bytes(),b'preserve')
