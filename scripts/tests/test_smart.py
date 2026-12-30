"""SMART fixtures exercise device selection and reporting without opening disks."""
from pathlib import Path
import json
import subprocess
from unittest import TestCase
from unittest.mock import patch

import dashboard
import monitor
import smart_collector as collector


def tree(disk='sda',uuid='volume',serial='one'):
    return {'blockdevices':[dict(name=disk,type='disk',serial=serial,rota=True,
                                 children=[dict(type='part',mountpoint='/media',uuid=uuid)])]}


def disk():
    return dict(mount='/media',name='sda1',disk='sda',state='OK',uuid='volume')


def sample(counter=3,temp=26):
    attrs = [dict(id=5,raw=dict(value=counter)),dict(id=199,raw=dict(value=0))]
    return collector.parse(dict(smart_status=dict(passed=True),temperature=dict(current=temp),
                                ata_smart_attributes=dict(table=attrs)),0)


class Smart(TestCase):
    def collect(self,result,old=None,now=1000,serial='one'):
        with patch.object(collector,'probe',return_value=result):
            return collector.collect(tree(serial=serial),{'/media':'volume'},old or {},now)

    def test_scope_requires_enrolled_mounted_disk(self):
        with patch.object(collector,'probe') as probe:
            for devices,allowed in [(tree(),{}),(tree(),{'/media':'other'}),
                                     (tree('../sda'),{'/media':'volume'}),(tree(),{'/other':'volume'})]:
                self.assertEqual(collector.collect(devices,allowed,{},10),{})
            probe.assert_not_called()

    def test_read_only_driver_selection(self):
        for usb,driver in [('04e8:4001','sntasmedia'),('0480:a301','sat'),('unknown','auto')]:
            with patch.object(collector,'bridge',return_value=usb),patch.object(subprocess,'run') as run:
                run.return_value = subprocess.CompletedProcess([],8,json.dumps({'smart_status':{'passed':False}}))
                result = collector.probe('sda')
                self.assertFalse(result['passed'])
                self.assertEqual(run.call_args.args[0],['/usr/sbin/smartctl','-j','-n','standby',
                                                        '-H','-A','-d',driver,'/dev/sda'])

    def test_failed_health_and_partial_data_are_not_discarded(self):
        for status in (8,72,12):
            data = collector.parse({'temperature':{'current':56}},status)
            self.assertIs(data['passed'],False)
            self.assertEqual(data['temperature'],56)
        self.assertEqual(collector.parse({},2)['state'],'ERROR')
        self.assertEqual(collector.parse({},0)['state'],'N/A')
        with patch.object(collector,'bridge',return_value=None),patch.object(subprocess,'run',side_effect=subprocess.TimeoutExpired('smartctl',12)):
            self.assertEqual(collector.probe('sda')['state'],'ERROR')

    def test_increases_and_temperature_with_drive_replacement(self):
        first = self.collect(sample())
        row = disk()
        monitor.smart(row,first,1000)
        self.assertFalse(any('increased' in w for w in monitor.smart_alerts(row)))
        self.assertEqual(row['warning_c'],50)
        second = self.collect(sample(5,55),first,1600)
        monitor.smart(row,second,1600)
        warnings = list(monitor.smart_alerts(row))
        self.assertTrue(any('increased by 2' in w for w in warnings))
        self.assertTrue(any('55 C' in w for w in warnings))
        replaced = self.collect(sample(9),second,2200,serial='new')
        self.assertFalse(replaced['/media']['last']['increases'])

    def test_t7_rotational_flag_and_spare_decline(self):
        # The Pi reports ROTA=1 for both physical drives on this USB hub.
        data = dict(sample(temp=55),driver='sntasmedia',protocol='NVMe',
                    values={'spare_percent':100})
        old = self.collect(data)
        new = self.collect(dict(data,values={'spare_percent':97}),old,1600)
        row = disk()
        monitor.smart(row,new,1600)
        self.assertEqual(row['warning_c'],65)
        self.assertFalse(any('temperature' in a for a in monitor.smart_alerts(row)))
        self.assertTrue(any('fell by 3' in a for a in monitor.smart_alerts(row)))

    def test_standby_stale_and_remount_never_claim_current_pass(self):
        first = self.collect(sample())
        asleep = collector.parse({'smartctl':{'messages':[{'string':'Device is in STANDBY mode'}]}},2)
        cached = self.collect(asleep,first,1600)
        row = disk()
        monitor.smart(row,cached,1601)
        self.assertEqual(row['smart_state'],'SLEEP')
        self.assertIsNone(row['temperature'])
        self.assertEqual(row['smart_details']['temperature'],26)
        monitor.smart(row,first,1700)
        self.assertEqual(row['smart_state'],'STALE')
        self.assertIsNone(row['smart'])
        for change in (dict(disk='sdb'),dict(uuid='other'),dict(state='MISSING')):
            row = dict(disk(),**change)
            monitor.smart(row,first,1000)
            self.assertIsNone(row['smart'])
            self.assertFalse(row['smart_details'])

    def test_nvme_deterioration_and_dashboard_views(self):
        result = collector.parse({'smart_status':{'passed':True},'nvme_smart_health_information_log':
            dict(temperature=67,media_errors=4,unsafe_shutdowns=106,critical_warning=1,
                 available_spare=7,available_spare_threshold=10,percentage_used=99)},0)
        cache = self.collect(result)
        cache['/media']['rotating'] = False
        row = dict(disk(),model='Samsung T7')
        monitor.smart(row,cache,1000)
        alerts = list(monitor.smart_alerts(row))
        self.assertTrue(any('media errors' in a for a in alerts))
        self.assertTrue(any('spare' in a for a in alerts))
        self.assertEqual(row['warning_c'],65)
        with patch.object(monitor,'command',return_value=''):
            snapshot = monitor.Monitor().sample()
        snapshot['devices'] = [row]
        overview = dashboard.render(snapshot)
        self.assertIn('67C',overview[7])
        self.assertIn('PASS',overview[7])
        details = '\n'.join(dashboard.details(snapshot,2,79))
        self.assertIn('unsafe shutdowns: 106',details)
        self.assertIn('media errors: 4',details)

    def test_privileged_unit_never_imports_from_checkout(self):
        directory = Path(collector.__file__).resolve().parents[1]/'systemd/smart'
        service = (directory/'backup-smart.service').read_text()
        self.assertIn('ExecStart=/usr/bin/python3 -I -S /usr/local/lib/linux-backup-smart/collector.py',service)
        self.assertIn('ProtectHome=yes',service)
        self.assertIn('OnUnitActiveSec=10min',(directory/'backup-smart.timer').read_text())
