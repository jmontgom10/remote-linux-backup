"""Exercise the public catalog API entirely under the isolated suite directory."""
from contextlib import ExitStack
from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
import signal
import sqlite3
import tempfile
import time
import unittest

from catalog import (Binding, CatalogError, check, connect, create, transaction,
                     generations as gen, migrations, operations as ops, records as rec)

HASH = sha256(b'abc').digest()
STAMP = (8,12,3,44,55)


def start(db, name='g', redundant=False):
    """Use fixed shared IDs to model the same plan on two devices."""
    gen.begin(db,name,'baseline' if name=='g' else 'sync',HASH,HASH,redundant)


def file(db, name='photo', version='v', path='p', generation='g', stamp=STAMP):
    """Publish synthetic source data and independent local evidence."""
    rec.accept(db,generation,version,3,HASH,'SOURCE_POWERSHELL',100,11,22,33)
    rec.place(db,generation,path,version,name)
    rec.observe(db,path,'baseline',HASH,stamp)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        """Use two empty pair roots. Never read the production configuration."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.base = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.hdd = Binding('pair','photos','primary','desk','user',r'D:\photos',
                           'hdd','disk-a',str(self.base/'hdd'))
        self.ssd = replace(self.hdd,role='redundant',storage_name='ssd',
                           storage_uuid='disk-b',pair_root=str(self.base/'ssd'))
        for spec in (self.hdd,self.ssd):
            Path(spec.pair_root).mkdir()
        self.path = create(self.hdd)
        self.db = self.stack.enter_context(connect(self.hdd))

    def peers(self, other='photo'):
        """Return two locally committed catalogs with distinct inode numbers."""
        create(self.ssd)
        peer = self.stack.enter_context(connect(self.ssd))
        for number,db in enumerate((self.db,peer)):
            start(db,redundant=True)
            with gen.publish(db,'g'):
                file(db,other if number else 'photo',stamp=(number,number+1,3,44,55))
        return peer

    def test_create_reopen_permissions_and_identity(self):
        self.assertEqual(self.path.stat().st_mode & 0o777,0o600)
        self.assertEqual(self.path.parent.stat().st_mode & 0o777,0o700)
        start(self.db)
        with gen.publish(self.db,'g'):
            file(self.db)
        with connect(self.hdd,readonly=True) as db:
            self.assertEqual(db.execute('SELECT sha256 FROM versions').fetchone()[0],HASH)
            with self.assertRaises(sqlite3.OperationalError):
                db.execute('DELETE FROM paths')
        for key in ('source_host','source_user','pair_id','storage_uuid','pair_name','role'):
            with self.subTest(key=key),self.assertRaises(CatalogError):
                with connect(replace(self.hdd,**{key:'wrong'})):
                    pass

    def test_no_implicit_enrollment(self):
        with self.assertRaises(CatalogError):
            create(self.hdd)
        (Path(self.ssd.pair_root)/'current').mkdir()
        with self.assertRaises(CatalogError):
            create(self.ssd)
        with self.assertRaises(CatalogError):
            with connect(self.ssd):
                pass
        self.assertFalse(self.ssd.directory().exists())

    def test_schema_and_foreign_keys(self):
        with self.assertRaises(sqlite3.IntegrityError):
            rec.place(self.db,'missing','p','v','file')
        self.db.execute('PRAGMA user_version=99')
        with self.assertRaises(CatalogError):
            with connect(self.hdd):
                pass

    def test_missing_safety_trigger_blocks_reopen(self):
        """A structurally valid SQLite file may have lost an application invariant."""
        self.db.execute('DROP TRIGGER freeze_version')
        with self.assertRaisesRegex(CatalogError,'schema differs'):
            with connect(self.hdd):
                pass

    def test_unmapped_accepted_version(self):
        start(self.db)
        with self.assertRaisesRegex(CatalogError,'Unmapped'):
            with gen.publish(self.db,'g'):
                rec.accept(self.db,'g','v',3,HASH,'SOURCE_SFTP',100)

    def test_corrupt_database(self):
        path = create(self.ssd)
        path.write_bytes(b'broken data'*300)
        with self.assertRaises((CatalogError,sqlite3.DatabaseError)):
            with connect(self.ssd):
                pass
        self.assertTrue(path.read_bytes().startswith(b'broken'))

    def test_immutable_versions_and_duplicate_content(self):
        db = self.db
        start(db)
        with gen.publish(db,'g'):
            file(db)
            file(db,'duplicate','v2','p2')
            with self.assertRaises(sqlite3.IntegrityError):
                rec.place(db,'g','p3','v','PHOTO')
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute('UPDATE versions SET sha256=zeroblob(32)')
        self.assertEqual(db.execute('SELECT count(*) FROM versions WHERE sha256=?',(HASH,)).fetchone()[0],2)

    def test_move_replace_history(self):
        db = self.db
        start(db)
        with gen.publish(db,'g'):
            file(db)
        start(db,'b')
        with self.assertRaises(CatalogError):
            with gen.publish(db,'b'):
                rec.move(db,'b','p','album/photo')
        with gen.publish(db,'b'):
            rec.move(db,'b','p','album/photo')
            rec.observe(db,'p','sync',HASH,STAMP)
        start(db,'c')
        with gen.publish(db,'c'):
            rec.archive(db,'c','p',500)
            rec.observe(db,'p','sync',HASH,STAMP)
            file(db,'album/photo','changed','p2','c')
        rows = db.execute('SELECT relative_path,version_id,expires_at FROM paths ORDER BY path_id')
        self.assertEqual(list(map(tuple,rows)),[('album/photo','v',500+30*86400),
                                              ('album/photo','changed',None)])

    def test_unsafe_names(self):
        for name in ('','../x','a/../b','/root','a//b','D:/x',r'a\b','.'):
            with self.assertRaises(CatalogError):
                rec.relative(name)

    def test_rollback_missing_observation(self):
        db = self.db
        start(db)
        with self.assertRaises(CatalogError):
            with gen.publish(db,'g'):
                rec.accept(db,'g','v',3,HASH,'SOURCE_SFTP',100)
                rec.place(db,'g','p','v','file')
        self.assertIsNone(gen.head(db))
        self.assertEqual(db.execute('SELECT count(*) FROM versions').fetchone()[0],0)
        with gen.publish(db,'g'):
            file(db)

    def test_replay_and_interruption(self):
        db = self.db
        start(db)
        args = (db,'g','op','copy',{'mtime':2})
        ops.intent(*args,new='v',expected=HASH)
        ops.advance(db,'op','copying')
        ops.advance(db,'op','copying',error='interrupted')
        ops.intent(*args,new='v',expected=HASH)
        with self.assertRaises(CatalogError):
            ops.intent(*args,new='other')
        with self.assertRaises(CatalogError):
            ops.advance(db,'op','complete')
        with connect(self.hdd) as reopened:
            self.assertEqual(next(ops.unfinished(reopened))['attempt_count'],1)
            with self.assertRaises(CatalogError):
                with gen.publish(reopened,'g'):
                    file(reopened)
            for phase in ('verified','published','complete'):
                ops.advance(reopened,'op',phase)
            with gen.publish(reopened,'g'):
                file(reopened)

    def test_kill_worker_mid_transaction(self):
        """Force dirty pages into the journal and leave no opportunity for cleanup."""
        start(self.db)
        pid = os.fork()
        if not pid:
            try:
                with connect(self.hdd) as child:
                    child.execute('PRAGMA cache_size=4')
                    with gen.publish(child,'g'):
                        for i in range(200):
                            file(child,str(i),str(i),str(i))
                        os.kill(os.getpid(),signal.SIGKILL)
            finally:
                os._exit(2)
        self.assertEqual(os.waitpid(pid,0)[1],signal.SIGKILL)
        with connect(self.hdd) as db:
            self.assertIsNone(gen.head(db))
            self.assertEqual(db.execute('SELECT count(*) FROM paths').fetchone()[0],0)
            with gen.publish(db,'g'):
                file(db)

    def test_acknowledgement_replay_and_restore_from_replica(self):
        peer = self.peers()
        self.assertFalse(gen.compare(self.db,peer))
        self.db.execute('UPDATE generations SET redundant_ack=1')
        self.assertFalse(gen.compare(self.db,peer))
        gen.acknowledge(self.db,peer)
        gen.acknowledge(self.db,peer)
        self.assertTrue(gen.compare(self.db,peer))
        with connect(self.ssd,readonly=True) as db:
            self.assertEqual(tuple(db.execute('SELECT relative_path,sha256 FROM paths JOIN versions USING(version_id)').fetchone()),('photo',HASH))

    def test_divergent_records(self):
        peer = self.peers('different')
        with self.assertRaises(CatalogError):
            gen.acknowledge(self.db,peer)

    def test_stale_peer_and_pending_work(self):
        peer = self.peers()
        gen.acknowledge(self.db,peer)
        start(self.db,'next',True)
        with self.assertRaises(CatalogError):
            gen.compare(self.db,peer)
        with gen.publish(self.db,'next'):
            rec.move(self.db,'next','p','new')
            rec.observe(self.db,'p','sync',HASH,STAMP)
        with self.assertRaises(CatalogError):
            gen.compare(self.db,peer)

    def test_scrub_failure_quarantine_recovery(self):
        db = self.db
        start(db)
        with gen.publish(db,'g'):
            file(db)
        before = next(rec.coverage(db,'current'))['last_ok']
        with transaction(db):
            self.assertEqual(rec.observe(db,'p','scrub',bytes(32),STAMP),'mismatch')
            rec.checkpoint(db,'current','s','p',1,0,0,3)
        self.assertEqual(next(rec.coverage(db,'current'))['last_ok'],before)
        with self.assertRaises(CatalogError):
            start(db,'blocked')
        incident = db.execute('SELECT incident_id FROM incidents').fetchone()[0]
        with transaction(db):
            rec.resolve(db,incident,'quarantined','saved','suspect/file')
            rec.observe(db,'p','recovery',HASH,STAMP)
            rec.resolve(db,incident,'repaired','verified',source='ssd')
            rec.checkpoint(db,'current','s',None,1,1,3,0,True)
        self.assertEqual(db.execute('SELECT count(*) FROM observations').fetchone()[0],2)
        gen.clear(db)

    def test_upgrade_preserves_old_snapshot(self):
        start(self.db)
        with gen.publish(self.db,'g'):
            file(self.db)
        backup = self.base/'snapshot'
        migrations.upgrade(self.db,backup,{2:lambda db:db.execute('ALTER TABLE catalog ADD COLUMN note TEXT')},3)
        check(self.db,3)
        with migrations.closing(migrations._connect(backup,True)) as saved:
            check(saved)
            self.assertEqual(gen.manifest(saved),gen.manifest(self.db))
        with self.assertRaises(FileExistsError):
            migrations.snapshot(self.db,backup)

    def test_failed_upgrade_rolls_back(self):
        def fail(db):
            db.execute('DROP TABLE scrub_state')
            raise RuntimeError('simulated failure')
        with self.assertRaises(RuntimeError):
            migrations.upgrade(self.db,self.base/'snapshot',{2:fail},3)
        check(self.db)

    def test_30000_synthetic_records(self):
        """Measure an isolated bulk load without imposing a hardware-specific deadline."""
        db = self.db
        started = time.monotonic()
        start(db)
        with gen.publish(db,'g'):
            for i in range(30000):
                file(db,f'photos/{i}.jpg',f'v{i}',f'p{i}')
        loaded = time.monotonic()
        self.assertEqual(sum(1 for row in rec.coverage(db,'current')),30000)
        print(f'Catalog benchmark: {loaded-started:.2f}s load, {time.monotonic()-loaded:.2f}s coverage, '
              f'{self.path.stat().st_size/1024**2:.2f} MiB',flush=True)
