"""Self-contained systemd SMART sampler. Only the installed copy runs as root."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

ALLOW = Path('/usr/local/lib/linux-backup-smart/devices.json')
CACHE = Path('/var/lib/linux-backup-smart/readings.json')
BRIDGES = {'04e8:4001':'sntasmedia', '04e8:61fb':'sntasmedia', '0480:a301':'sat'}
ATA = {5:'reallocated', 9:'hours', 12:'cycles', 192:'power_off_retracts',
       196:'reallocation_events', 197:'pending', 198:'uncorrectable', 199:'crc_errors'}
NVME = {'media_errors':'media_errors','num_err_log_entries':'error_entries',
        'unsafe_shutdowns':'unsafe_shutdowns','critical_warning':'critical_warning',
        'percentage_used':'wear_percent','available_spare':'spare_percent',
        'available_spare_threshold':'spare_threshold','power_on_hours':'hours',
        'power_cycles':'cycles','warning_temp_time':'warm_minutes','critical_comp_time':'hot_minutes'}
COUNTERS = {'reallocated','reallocation_events','pending','uncorrectable','crc_errors',
            'power_off_retracts','unsafe_shutdowns','media_errors','error_entries',
            'warm_minutes','hot_minutes'}


def bridge(name):
    """Identify the USB bridge associated with a block device."""
    # Match the nearest USB device, never the powered hub above it.
    for parent in (Path('/sys/class/block')/name).resolve().parents:
        if (parent/'idVendor').exists():
            return ':'.join((parent/key).read_text().strip().lower() for key in ('idVendor','idProduct'))
    return None


def targets(tree, allowed):
    """Select physical drives for enrolled mounted filesystems."""
    # Device letters can change after reconnect. Resolve only direct disks
    # and their partitions, and require BOTH the enrolled mount and UUID.
    # Never accept a device path or smartctl argument from configuration.
    for disk in tree['blockdevices']:
        name = disk['name']
        if disk['type']!='disk' or not re.fullmatch(r'sd[a-z]+|nvme\d+n\d+',name):
            continue
        for node in [disk,*disk.get('children',[])]:
            if node['type'] not in ('disk','part'):
                continue
            mount,uuid = node.get('mountpoint'),node.get('uuid')
            if mount and uuid and allowed.get(mount)==uuid:
                # Do not disclose drive serial numbers in the dashboard.
                tag = hashlib.sha256(json.dumps([uuid,disk.get('serial'),disk.get('model')]).encode()).hexdigest()
                yield mount,uuid,name,tag,bool(disk.get('rota'))


def parse(report, status):
    """Convert a SMART report and its exit bits into health observations."""
    # smartctl returns a bitmask. Health failures intentionally have nonzero
    # status and useful JSON. A sleeping disk has no current measurements.
    messages = report.get('smartctl',{}).get('messages',[])
    if any(re.search(r'\b(STANDBY|SLEEP)\b',m.get('string',''),re.I) for m in messages):
        return {'state':'SLEEP'}
    health = report.get('smart_status',{}).get('passed')
    if status < 0 or status & 3:
        return {'state':'ERROR'}
    if status & 8:
        health = False
    values = {}
    for entry in report.get('ata_smart_attributes',{}).get('table',[]):
        key = ATA.get(entry.get('id'))
        if key:
            values[key] = entry.get('raw',{}).get('value')
    nvme = report.get('nvme_smart_health_information_log',{})
    values.update({key:nvme[k] for k,key in NVME.items() if k in nvme})
    temp = report.get('temperature',{}).get('current',nvme.get('temperature'))
    if type(temp) not in (int,float) or not -50 <= temp <= 150:
        temp = None
    if type(health) is not bool:
        health = None
    if temp is None and health is None:
        return {'state':'N/A'}
    return dict(state='PARTIAL' if status & 4 else 'OK',passed=health,temperature=temp,
                values={k:v for k,v in values.items() if type(v) is int},
                flags=status & 0xf0,protocol=report.get('device',{}).get('protocol'))


def probe(name):
    """Run a bounded device query without intentionally waking standby disks."""
    try:
        usb = bridge(name)
        driver = BRIDGES.get(usb,'auto')
        # Use a fixed read-only operation. Unknown devices use smartctl's
        # own detection, never a trial sequence of vendor-specific commands.
        proc = subprocess.run(['/usr/sbin/smartctl','-j','-n','standby','-H','-A',
                               '-d',driver,'/dev/'+name], capture_output=True, timeout=12)
        return dict(parse(json.loads(proc.stdout),proc.returncode),bridge=usb,driver=driver)
    except (OSError,ValueError,TypeError,AttributeError,subprocess.TimeoutExpired):
        return {'state':'ERROR'}


def collect(tree, allowed, previous, now):
    """Refresh enrolled devices while retaining relevant sample history."""
    readings, sampled = {}, {}
    for mount,uuid,name,tag,rotating in targets(tree,allowed):
        if name not in sampled:
            sampled[name] = probe(name)
        result = sampled[name]
        old = previous.get(mount,{})
        if old.get('tag') != tag:
            old = {}
        # Some USB bridges expose an NVMe SSD as rotational in lsblk.
        # Prefer the reported protocol or known NVMe translation driver.
        if result.get('protocol') == 'NVMe' or result.get('driver') == 'sntasmedia':
            rotating = False
        row = dict(uuid=uuid,disk=name,tag=tag,rotating=rotating,checked=now,
                   state=result['state'],driver=result.get('driver'),bridge=result.get('bridge'))
        # Retain a dated last sample across sleep, timeouts and reconnects.
        # Compare consecutive successful samples of the same physical disk.
        if result['state'] in ('OK','PARTIAL'):
            prior = old.get('last',{}).get('values',{})
            deltas = {k:v-prior[k] for k,v in result['values'].items()
                      if k in COUNTERS and k in prior and v>prior[k]}
            spare = result['values'].get('spare_percent')
            drop = max(0,prior.get('spare_percent',spare)-spare) if spare is not None else 0
            row['last'] = dict(result,measured=now,increases=deltas,spare_drop=drop)
        elif 'last' in old:
            row['last'] = old['last']
        readings[mount] = row
    return readings


def main():
    """Publish hardware observations for the unprivileged dashboard."""
    allowed = json.loads(ALLOW.read_text())
    tree = json.loads(subprocess.check_output(
        ['/usr/bin/lsblk','-J','-o','NAME,TYPE,MOUNTPOINT,UUID,SERIAL,MODEL,ROTA'],timeout=10))
    try:
        previous = json.loads(CACHE.read_text())
    except (FileNotFoundError,ValueError):
        previous = {}
    data = collect(tree,allowed,previous,time.time())
    # systemd supplies a root-owned writable state directory. Its group can
    # read the sanitized results but cannot replace files or direct polling.
    with tempfile.NamedTemporaryFile(mode='w',dir=CACHE.parent,delete=False) as output:
        json.dump(data,output)
        os.fchmod(output.fileno(),0o640)
    os.replace(output.name,CACHE)


if __name__=='__main__':
    main()
