"""Schema 2 acceptance checks using disposable folders and synthetic block graphs."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib
from unittest import TestCase
from unittest.mock import patch

import backup
import config
import settings
import storage_checks as checks
from storage_plan import parse


class StoragePlanTests(TestCase):
    def setUp(self):
        """Model two independent mounts without needing mount privileges."""
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.data = tomllib.loads((settings.BASE/'doc/v2/backup.example.toml').read_text())
        self.data['scrub']['enabled'] = False
        self.data['pair'] = self.data['pair'][:1]
        self.pair = self.data['pair'][0]
        self.pair['enabled'] = True
        self.mounts = []
        self.disks = {}
        for i,dev in enumerate(self.data['storage']):
            mount = self.base/dev['name']
            mount.mkdir()
            dev.update(mount=str(mount),root=str(mount/'mirrors'),minimum_free_gib=0)
            self.pair[['destination','redundant'][i]] = str(mount/'mirrors'/'test')
            number = f'8:{1+i*16}'
            self.mounts.append({'target':str(mount),'uuid':dev['uuid'],'maj:min':number,
                                'fsroot':'/','id':i+50,'fstype':'ext4'})
            self.disks[number] = {f'dev:8:{i*16}'}
        for key in ('key','known_hosts'):
            path = self.base/key
            path.write_text('stub')
            self.data['remote'][key] = str(path)

    def test_review_all_disabled_example(self):
        """Validate the actual published file, including disabled replica paths."""
        sample = settings.BASE/'doc/v2/backup.example.toml'
        plan = parse(tomllib.loads(sample.read_text()))
        self.assertEqual(len(plan.owners),5)
        self.assertEqual(plan.devices,[])
        with self.assertRaisesRegex(ValueError,'No enabled'):
            plan.executable()
        result = subprocess.check_output([sys.executable,'scripts/config.py',sample],text=True)
        self.assertIn('Schema 2 valid',result)

    def test_invalid_settings_and_injected_calendars(self):
        cases = [('schema_version',None,True),('schema_version',None,3),('unexpected',None,1),
                 ('storage',None,{}),('pair',None,[]),('monitor','raspberry_pi',1),
                 ('remote','host','ssh://user@example'),('remote','key','secret'),
                 ('schedule','on_calendar','daily\nExecStart=/bin/true'),
                 ('scrub','on_calendar','not a calendar'),('scrub','target_coverage_days',0),
                 ('integrity','full_check_calendar',''),('integrity','algorithm','md5'),
                 ('deletion',None,{'percent':5}),('retention','days',False),
                 ('dashboard','storage_percent',[10,10,80]),('dashboard','ssd_warning_c',101),
                 ('redundancy','failure_policy','degraded'),('remote','typo',True)]
        for section,key,value in cases:
            data = deepcopy(self.data)
            if key is None:
                data[section] = value
            else:
                data[section][key] = value
            with self.subTest(section=section,key=key),self.assertRaises(ValueError):
                parse(data)
        self.data['recovery'].update(automatic_repair=True,quarantine_corrupt_files=False)
        with self.assertRaises(ValueError):
            parse(self.data)

    def test_pair_paths_and_cross_role_collisions(self):
        original = self.pair['destination']
        root = self.data['storage'][0]['root']
        for path in ['relative',root,root+'2/out',root+'/x/../y',root+'//x',root+'/.x',
                     root+'/x/current',root+'/history/x',root+'/./x',root+'/x\n']:
            with self.subTest(path=path),self.assertRaises(ValueError):
                parse(dict(self.data,pair=[dict(self.pair,destination=path)]))
        for source in ['D:relative','//host/share','D:/../a','D:/a\nb','D:/a.']:
            with self.subTest(source=source),self.assertRaises(ValueError):
                parse(dict(self.data,pair=[dict(self.pair,source=source)]))
        self.data['pair'].append(dict(self.pair,name='second',enabled=False,
                                     destination=self.pair['redundant']+'/sub'))
        with self.assertRaisesRegex(ValueError,'overlapping'):
            parse(self.data)
        self.data['pair'].pop()
        self.pair['redundant'] = original+'-other'
        with self.assertRaisesRegex(ValueError,'different storage'):
            parse(self.data)

    def test_duplicate_names_mounts_and_uuids(self):
        for key in ('mount','uuid','name'):
            data = deepcopy(self.data)
            data['storage'][1][key] = data['storage'][0][key]
            with self.subTest(key=key),self.assertRaises(ValueError):
                parse(data)
        self.data['monitor']['extra'] = [dict(mount=self.mounts[0]['target'],uuid='other')]
        with self.assertRaises(ValueError):
            parse(self.data)

    def test_approved_disks_and_missing_targets_do_not_create_directories(self):
        plan = parse(self.data)
        with patch.object(checks,'read_topology',return_value=(self.mounts,self.disks)):
            self.assertEqual(set(checks.preflight(plan)),{'toshiba','samsung'})
            self.assertFalse(Path(self.pair['destination']).exists())
            with self.assertRaisesRegex(ValueError,'Replication'):
                plan.executable()
            Path(self.data['remote']['key']).unlink()
            with self.assertRaisesRegex(ValueError,'remote.key'):
                checks.preflight(plan)

    def test_missing_wrong_bind_and_nested_mount(self):
        plan = parse(self.data)
        hdd,ssd = self.mounts
        for rows in [[hdd],[hdd,dict(ssd,uuid='changed')],[hdd,dict(ssd,fsroot='/other')],
                     [hdd,ssd,dict(hdd,target='/alias')],[hdd,dict(ssd,fstype='btrfs')],
                     [hdd,ssd,dict(ssd,target=self.pair['destination']+'/current',fsroot='/x')]]:
            with self.subTest(rows=rows),self.assertRaises(ValueError):
                checks.inspect(plan,rows,self.disks)
        with self.assertRaisesRegex(ValueError,'unknown physical'):
            checks.inspect(plan,self.mounts,{})

    def test_same_disk_partitions_and_shared_raid_members(self):
        def node(kind,number,*children):
            return {'type':kind,'maj:min':number,'physical':True,'children':children}
        a,b = node('part','8:1'),node('part','8:17')
        layouts = [
            [node('disk','8:0',a,b)],
            [node('disk','8:0',a,node('raid1','8:17')),node('disk','8:16',node('raid1','8:17'))],
            [dict(node('disk','8:0',a),wwn='same'),dict(node('disk','8:16',b),wwn='same')]]
        for tree in layouts:
            with self.assertRaisesRegex(ValueError,'share physical'):
                checks.inspect(parse(self.data),self.mounts,checks.physical_disks(tree))

    def test_symlink_swap_after_validation_and_reserve(self):
        plan = parse(self.data)
        root = Path(plan.storage[0]['root'])
        root.symlink_to(self.base,target_is_directory=True)
        with self.assertRaisesRegex(ValueError,'symlink'):
            checks.preflight(plan)
        with self.assertRaisesRegex(ValueError,'insufficient'):
            checks.capacity(dict(plan.storage[0],minimum_free_gib=2**50))

    def test_capacity_checks_systemd_writable_root_and_preinstall_parent(self):
        """The unit grants writes to the storage root inside a read-only mount."""
        device = self.data['storage'][0]
        mount,root = Path(device['mount']),Path(device['root'])
        with patch.object(checks.os,'statvfs',wraps=os.statvfs) as probe:
            checks.capacity(device)
            probe.assert_called_once_with(mount)
            root.mkdir()
            checks.capacity(device)
            probe.assert_called_with(root)
        with patch.object(checks.os,'statvfs') as probe:
            probe.return_value.f_flag = os.ST_RDONLY
            with self.assertRaisesRegex(ValueError,'read-only'):
                checks.capacity(device)

    def test_legacy_conversion_does_not_overwrite_or_enroll_extra(self):
        old = tomllib.loads((settings.BASE/'backup.example.toml').read_text())
        old['pair'][0]['destination'] = 'notes'
        old['monitor']['extra'] = [dict(mount='/srv/other',uuid='extra')]
        old['integrity'] = dict(mode='periodic',full_check_calendar='weekly')
        plan = config.convert(old)
        self.assertEqual(len(plan.storage),1)
        self.assertEqual(len(plan.devices),2)
        self.assertEqual(plan.data['pair'][0]['destination'],'/srv/backup/mirrors/notes')
        self.assertNotIn('redundant',plan.data['pair'][0])
        self.assertEqual(plan.data['integrity']['full_check_calendar'],'weekly')
        output = self.base/'draft.toml'
        config.draft(plan,output)
        self.assertEqual(output.stat().st_mode & 0o777,0o600)
        self.assertEqual(parse(tomllib.loads(output.read_text())).data,plan.data)
        with self.assertRaises(FileExistsError):
            config.draft(plan,output)
        with self.assertRaises(ValueError):
            config.draft(plan,self.base/'backup.toml')

    def test_primary_only_pair_on_each_disk_in_separate_checkout(self):
        """Use the real settings loader and local rclone with isolated pair trees."""
        replica = self.pair.pop('redundant')
        self.data['pair'].append(dict(self.pair,name='second',destination=replica))
        for dev in self.data['storage']:
            Path(dev['root']).mkdir()
        self.data['monitor']['raspberry_pi'] = False
        (self.base/'backup.toml').write_text(config.render(parse(self.data)))
        shutil.copytree(settings.BASE/'scripts',self.base/'scripts')
        shutil.copytree(settings.BASE/'systemd',self.base/'systemd')
        # No remote commands, service activation or production mount access.
        # The physical-device checks have dedicated fault tests above.
        code = """
from pathlib import Path
from unittest.mock import patch
import backup, settings, monitor
assert len(settings.ROOTS)==2
with patch.object(backup,'drive'):
    for i,(root,src) in enumerate(backup.pairs()):
        assert settings.owner(root)==settings.STORAGES[i]
        source = Path.cwd()/str(i)
        source.mkdir()
        (source/'file').write_text(str(i))
        backup.initialize([(root,str(source))])
        assert (root/'current/file').read_text()==str(i)
        assert settings.owner(root)['uuid'] in (root/'.verified').read_text()
        # The dashboard looks up the configured Windows identity. Stand in
        # for that identity only after checking the local copy's real marker.
        (root/'.verified').write_text(backup.identity(src,root))
rows=monitor.datasets({}, {}, {settings.STORAGES[1]['mount']})
assert [row['state'] for row in rows]==['OFFLINE','VERIFIED'],rows
"""
        subprocess.run([sys.executable,'-c',code],cwd=self.base,check=True,
                       env=dict(os.environ,PYTHONPATH=str(self.base/'scripts')))
