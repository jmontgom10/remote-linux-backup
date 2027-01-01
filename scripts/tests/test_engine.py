"""Stage 5A/B regression suite. No Windows credentials or mounted disks needed."""
from contextlib import redirect_stdout
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import json
import tomllib

import catalog
from engine import inventory, preview
from engine.models import Accepted
from engine.planner import plan
from integrity import Changed, Reference, Stamp
from integrity.verification import identity
from storage_plan import parse


def stamp(number):
    """Equal lengths force the planner to distinguish content by hash or identity."""
    return Stamp(3,20,10,30,str(number))


def digest(value):
    return sha256(value.encode()).digest()


class EnginePlanning(TestCase):
    def setUp(self):
        self.policy = dict(remote=dict(track_moves=True),pipeline=dict(reuse_local_content=True),
                           deletion=dict(minimum=1,percent=5,maximum=100))
        self.old = {n:Accepted(stamp(n),(1,i,3,4,5),digest(n)) for i,n in enumerate('abc')}
        self.current = {n:r.local for n,r in self.old.items()}
        self.source = {n:r.source for n,r in self.old.items()}
        self.query = Mock(side_effect=lambda sizes:{
            n:Reference(self.source[n],digest(self.source[n].identity),'SOURCE_WINDOWS') for n in sizes})
        self.confirm = Mock(side_effect=lambda n,s:self.old[n].digest)

    def run_plan(self,**kw):
        return plan(self.source,self.current,self.old,self.policy,self.query,self.confirm,**kw)

    def test_no_changes_skip_all_content_reads(self):
        result = self.run_plan()
        self.assertEqual([a.kind for a in result.actions],['UNCHANGED']*3)
        self.query.assert_not_called()
        self.confirm.assert_not_called()
        self.assertEqual(result.network,0)

    def test_metadata_and_new_and_modified(self):
        self.source['a'] = replace(stamp('a'),changed=31)
        self.source['b'] = stamp('x')
        self.source['new'] = Stamp(12,0)
        result = self.run_plan()
        self.assertEqual([a.kind for a in result.actions],['METADATA_ONLY','MODIFIED','UNCHANGED','NEW'])
        self.assertEqual((result.network,result.additional,result.history),(15,15,3))
        self.query.assert_called_once_with({'a':3,'b':3})

    def test_case_only_move_and_deletion_budget(self):
        self.source = {'A':stamp('a'),'b':stamp('b')}
        result = self.run_plan()
        self.assertEqual((result.reused,result.network,result.history),(3,0,3))
        self.assertFalse(result.blockers)
        self.assertEqual(result.actions[0].origin,'a')
        del self.source['b']
        self.assertIn('Deletion budget',self.run_plan().blockers[0])

    def test_identity_priority_among_duplicates(self):
        self.old['b'] = replace(self.old['b'],digest=digest('a'))
        self.source = {'z':stamp('a'),'x':stamp('a2'),'c':stamp('c')}
        self.query.side_effect = lambda sizes:{n:Reference(self.source[n],digest('a'),'SOURCE_WINDOWS')
                                               for n in sizes}
        self.assertEqual({a.name:a.origin for a in self.run_plan().actions if a.origin},
                         {'z':'a','x':'b'})

    def test_duplicate_copy_is_independent(self):
        self.source['copy'] = stamp('a')
        result = self.run_plan()
        self.assertEqual((result.reused,result.network,result.additional),(3,0,3))
        self.policy['pipeline']['reuse_local_content'] = False
        self.assertEqual(self.run_plan().network,3)

    def test_closed_swap_and_conflicting_local_bytes(self):
        self.source.update(a=stamp('b'),b=stamp('a'))
        result = self.run_plan()
        self.assertEqual(result.cycles,[['a','b']])
        self.assertEqual((result.network,result.history),(0,0))
        self.confirm.side_effect = lambda *args:bytes(32)
        with self.assertRaisesRegex(ValueError,'digest mismatch'):
            self.run_plan()

    def test_complete_vs_partial_subtree(self):
        self.old = {'old/'+n:r for n,r in self.old.items()}
        self.current = {n:r.local for n,r in self.old.items()}
        self.source = {'new/'+n:s for n,s in self.source.items()}
        options = dict(local_dirs={'old','old/empty'},source_dirs={'new','new/empty'})
        self.assertEqual(self.run_plan(**options).directories,[('old','new')])
        self.source['new/a'] = stamp('changed')
        partial = self.run_plan(**options)
        self.assertFalse(partial.directories)
        self.assertEqual(partial.reused,6)
        self.assertEqual(partial.network,3)

    def test_local_anomalies_block_reuse(self):
        del self.current['a']
        self.current['b'] = (1,2,3,4,999)
        self.current['extra'] = (1,8,2,3,4)
        result = self.run_plan()
        self.assertEqual(len(result.blockers),3)
        self.assertEqual([a.kind for a in result.actions],
                         ['MISSING_LOCAL','LOCAL_CHANGED','UNCHANGED','UNKNOWN'])

    def test_incomplete_and_unstable_source(self):
        self.source['b'] = None
        self.source['c'] = stamp('other')
        self.query.side_effect = lambda sizes:{'c':Changed('locked')}
        result = self.run_plan()
        self.assertEqual(len(result.blockers),2)
        self.assertEqual(result.history,0)
        self.query.side_effect = lambda sizes:{}
        with self.assertRaises(ValueError):
            self.run_plan()
        self.source.clear()
        with self.assertRaises(ValueError):
            self.run_plan()

    def test_sftp_conservative_estimate(self):
        self.source['a'] = stamp('x')
        result = plan(self.source,self.current,self.old,self.policy,None,self.confirm)
        self.assertEqual(result.network,3)
        self.confirm.assert_not_called()

    def test_file_directory_collision(self):
        self.assertTrue(self.run_plan(source_dirs={'b'}).blockers)

    def test_unstable_move_never_counts_as_deletion(self):
        self.source = {'renamed':None,'b':stamp('b')}
        result = self.run_plan()
        self.assertEqual(result.history,0)
        self.assertEqual([a.kind for a in result.actions].count('UNRESOLVED'),2)

    def test_duplicate_subtree_reserves_matching_suffixes(self):
        self.old = {'a/x':self.old['a'],'b/y':replace(self.old['b'],digest=digest('a'))}
        self.current = {n:r.local for n,r in self.old.items()}
        self.source = {'c/y':stamp('fresh'),'d/x':stamp('fresh2')}
        self.query.side_effect = lambda sizes:{n:Reference(self.source[n],digest('a'),'SOURCE_WINDOWS')
                                               for n in sizes}
        self.assertEqual([a.origin for a in self.run_plan().actions],['b/y','a/x'])


class EngineInventory(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.raw = tomllib.loads(Path('doc/v2/backup.example.toml').read_text())
        self.root = self.base/'backup'/'photos'
        self.raw['storage'] = self.raw['storage'][:1]
        self.device = self.raw['storage'][0]
        self.device.update(root=str(self.root.parent),mount=str(self.base))
        self.spec = dict(name='photos',source='D:/photos',destination=str(self.root),enabled=True)
        self.raw['pair'] = [self.spec]
        self.raw['monitor']['raspberry_pi'] = False
        self.config = parse(self.raw)
        self.remote = self.raw['remote']
        self.binding = catalog.Binding('pair','photos','primary',self.remote['host'],self.remote['user'],
                                       'D:/photos',self.device['name'],self.device['uuid'],str(self.root))

    def enroll(self):
        self.root.mkdir(parents=True)
        path = catalog.create(self.binding)
        (self.root/'current').mkdir()
        target = self.root/'current'/'a'
        target.write_bytes(b'abc')
        with catalog.connect(self.binding) as db:
            catalog.generations.begin(db,'g','baseline',bytes(32),bytes(32),False)
            with catalog.generations.publish(db,'g'):
                catalog.records.accept(db,'g','v',3,digest('abc'),'SOURCE_WINDOWS',10)
                catalog.records.place(db,'g','p','v','a')
                catalog.records.remember(db,'g','p',stamp(1))
                catalog.records.observe(db,'p','baseline',digest('abc'),identity(target))
        return path

    def test_readonly_real_catalog_and_hold(self):
        path = self.enroll()
        hold = self.base/'hold'
        hold.write_text('thermal')
        original = path.read_bytes()
        with patch.object(preview,'HOLD',hold),patch.object(preview,'Source') as source, \
             patch.object(preview,'preflight',return_value={}),patch.object(preview,'capacity'), \
             redirect_stdout(StringIO()) as output:
            source.return_value.scan.return_value = ({'a':stamp(1)},set())
            self.assertEqual(preview.review(self.config),2)
            self.assertIn('UNCHANGED',output.getvalue())
            self.assertIn('Safety hold active',output.getvalue())
        self.assertEqual(path.read_bytes(),original)
        self.assertEqual(hold.read_text(),'thermal')

    def test_snapshot_rename_and_stale_inventory(self):
        self.enroll()
        moved = ({'new':stamp(1)},set())
        with patch.object(preview,'Source') as source:
            source.return_value.scan.return_value = moved
            source.return_value.worker.query.return_value = {'new':Reference(stamp(1),digest('abc'),'SOURCE_WINDOWS')}
            result = preview.inspect(self.spec,self.config)[0]
            self.assertEqual(result.reused,3)
            self.assertTrue((self.root/'current/a').exists())
            source.return_value.scan.side_effect = [moved,({'a':stamp(1)},set())]
            with self.assertRaisesRegex(ValueError,'inventory changed'):
                preview.inspect(self.spec,self.config)

    def test_fresh_pair_and_unrecognized_data(self):
        self.assertEqual(preview.snapshot(self.spec,self.config),({},set(),{},None))
        self.assertFalse(self.root.exists())
        self.root.mkdir(parents=True)
        (self.root/'current').mkdir()
        with self.assertRaisesRegex(ValueError,'Unrecognized'):
            preview.snapshot(self.spec,self.config)

    def test_wrong_binding_and_pending_generation(self):
        self.enroll()
        with self.assertRaises(catalog.CatalogError):
            preview.snapshot(dict(self.spec,source='D:/other'),self.config)
        with catalog.connect(self.binding) as db:
            catalog.generations.begin(db,'next','sync',bytes(32),bytes(32),False)
        with self.assertRaises(catalog.CatalogError):
            preview.snapshot(self.spec,self.config)

    def test_alias_and_symlink_rejected(self):
        with self.assertRaises(ValueError):
            inventory.unique(['A','a'])
        with self.assertRaises(ValueError):
            inventory.unique(['../a'])
        (self.base/'link').symlink_to(self.base,target_is_directory=True)
        with self.assertRaises(ValueError):
            inventory.local(self.base)

    def test_sftp_listing_and_invalid_rows(self):
        self.raw['remote']['track_moves'] = False
        self.raw['integrity']['source_hash_method'] = 'sftp'
        provider = inventory.Source(parse(self.raw).data,self.spec)
        row = dict(Path='a',Size=0,ModTime='2026-01-01T00:00:00Z',IsDir=False)
        with patch('engine.inventory.subprocess.run') as run:
            run.return_value.stdout = json.dumps([row])
            self.assertEqual(provider.scan()[0]['a'].size,0)
            for listing in ([],[row,row],[dict(row,Size=-1)]):
                run.return_value.stdout = json.dumps(listing)
                with self.assertRaises(ValueError):
                    provider.scan()

    def test_pipeline_validation(self):
        for field,value in [('transfer_workers',5),('verification_workers',True),
                            ('staging_files',0),('staging_mib',32),('reuse_local_content',1)]:
            with self.subTest(field=field),self.assertRaises(ValueError):
                parse(dict(self.raw,pipeline={field:value}))

    def test_combined_capacity_on_one_disk(self):
        self.raw['pair'].append(dict(self.spec,name='notes',destination=str(self.root.parent/'notes')))
        result = plan({'file':stamp('x')},{},{},self.config.data,None,None)
        with patch.object(preview,'preflight',return_value={}),patch.object(preview,'HOLD',self.base/'absent'), \
             patch.object(preview,'inspect',return_value=(result,1,0,False)), \
             patch.object(preview,'capacity',side_effect=ValueError('full')) as space,redirect_stdout(StringIO()):
            self.assertEqual(preview.review(parse(self.raw)),2)
            self.assertEqual(space.call_args.args[1],6)

    def test_metadata_refresh_preserves_original_version(self):
        self.enroll()
        with catalog.connect(self.binding) as db:
            catalog.generations.begin(db,'g2','sync',bytes(32),bytes(32),False)
            with catalog.generations.publish(db,'g2'):
                catalog.records.remember(db,'g2','p',stamp(2))
                catalog.records.observe(db,'p','sync',digest('abc'),identity(self.root/'current'/'a'))
            self.assertEqual(db.execute('SELECT count(*) FROM versions').fetchone()[0],1)
        self.assertEqual(preview.snapshot(self.spec,self.config)[2]['a'].source,stamp(2))
