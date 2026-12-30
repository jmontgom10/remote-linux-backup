"""Read-only Linux observations shared by the CLI, curses and JSON views."""
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time

import backup
import schedule
import telemetry
from settings import DATA, ROOT, DEVICES, CHECK_CALENDAR, PI

JOBS = {'backup':'sync','backup-baseline':'copy','backup-verify':'verify',
        'backup-audit':'audit','backup-initialize':'initialize','backup-approval':'sync'}
LABEL = dict(copy='COPYING', verify='VERIFYING', audit='AUDITING', sync='SYNCING',
             initialize='INITIALIZING')


def storage_thresholds(data):
    # Interpret display policy only in the viewer. A typo here should
    # never prevent a scheduled backup from protecting the user's files.
    policy = data.get('dashboard',{})
    if isinstance(policy,dict) and not set(policy)-{'storage_percent'}:
        values = policy.get('storage_percent',[80,90,95])
        if (isinstance(values,list) and len(values)==3 and all(type(x) is int for x in values)
                and 0 < values[0] < values[1] < values[2] <= 100):
            return values
    raise SystemExit('Use [dashboard] storage_percent = [80, 90, 95] with three increasing percentages')


def storage_level(percent):
    return sum(percent>=limit for limit in storage_thresholds(DATA))


def command(*args):
    try:
        return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL,
                                       timeout=3, errors='replace').strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def value(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ''


def epoch(text):
    return int(text[1:]) if text.startswith('@') and text[1:].isdigit() else None


def services():
    fields = ('Id,ActiveState,UnitFileState,TimersCalendar,NextElapseUSecRealtime,'
              'ExecMainExitTimestamp,ExecMainStatus,Result,LastTriggerUSec')
    raw = command('systemctl','show','--timestamp=unix','-p',fields,
                  'backup.timer','backup-audit.timer',*(name+'.service' for name in JOBS))
    units = {}
    for block in raw.split('\n\n'):
        row = dict(line.split('=',1) for line in block.splitlines() if '=' in line)
        if 'Id' in row:
            units[row['Id']] = row
    timers, jobs = {}, {}
    for name,mode in JOBS.items():
        u = units.get(name+'.service',{})
        if u:
            jobs[name] = dict(mode=mode, state=u.get('ActiveState'), result=u.get('Result'),
                              status=u.get('ExecMainStatus'), end=epoch(u.get('ExecMainExitTimestamp','')))
    for name,mode,expression in [('backup','sync',schedule.calendar(DATA)),
                                 ('backup-audit','audit',CHECK_CALENDAR)]:
        u = units.get(name+'.timer',{})
        actual = re.search(r'OnCalendar=(.*?) ;', u.get('TimersCalendar',''))
        timers[mode] = dict(configured=expression, installed=actual[1] if actual else None,
                            state=u.get('ActiveState','unknown'), enabled=u.get('UnitFileState','unknown'),
                            next=epoch(u.get('NextElapseUSecRealtime','')),
                            last=epoch(u.get('LastTriggerUSec','')))
    return timers,jobs


def devices():
    # A partition inherits model and bus from its parent. Never report the
    # capacity of the underlying root filesystem when a USB disk is absent.
    try:
        tree = json.loads(command('lsblk','-bJ','-o','NAME,MODEL,MOUNTPOINT,UUID,FSTYPE,TRAN,SIZE'))
    except ValueError:
        tree = {}
    nodes = {}
    def visit(node,model=None,bus=None,disk=None):
        model = node.get('model') or model
        bus = node.get('tran') or bus
        disk = disk or node.get('name')
        if node.get('mountpoint'):
            nodes[node['mountpoint']] = dict(name=node['name'],model=model, bus=bus,disk=disk,
                                              uuid=node.get('uuid'),fs=node.get('fstype'),
                                              capacity=node.get('size'))
        for child in node.get('children',[]):
            visit(child,model,bus,disk)
    for node in tree.get('blockdevices',[]):
        visit(node)
    result = []
    for spec in DEVICES:
        mount = spec['mount']
        row = dict(nodes.get(mount,{}), mount=mount, expected=spec['uuid'])
        row['state'] = 'MISSING' if tree else 'UNKNOWN'
        if 'name' in row:
            row['state'] = 'WRONG UUID'
            if row['uuid'] == spec['uuid']:
                try:
                    total,used,free = shutil.disk_usage(mount)
                    row.update(total=total,used=used,free=free,percent=round(100*used/max(1,used+free),1),state='OK')
                    row['level'] = storage_level(row['percent'])
                except OSError:
                    row['state'] = 'UNAVAILABLE'
        result.append(row)
    return result


def smart(disk):
    # Optional only. Never request privilege or spin up a standby disk.
    if disk and shutil.which('smartctl'):
        text = command('smartctl','-j','-n','standby','-H','-A','/dev/'+disk)
        try:
            report = json.loads(text)
            return report.get('smart_status',{}).get('passed'),report.get('temperature',{}).get('current')
        except ValueError:
            pass
    return None,None


def counters():
    cpu = list(map(int,value('/proc/stat').splitlines()[0].split()[1:9]))
    rx = tx = 0
    for line in value('/proc/net/dev').splitlines()[2:]:
        name,_,data = line.partition(':')
        if name.strip() != 'lo':
            fields = data.split()
            rx += int(fields[0])
            tx += int(fields[8])
    # Linux diskstats reports 512-byte sectors regardless of device format.
    disk = {}
    for line in value('/proc/diskstats').splitlines():
        parts = line.split()
        if len(parts)>=10:
            disk[parts[2]] = (int(parts[5])*512,int(parts[9])*512)
    return time.monotonic(),sum(cpu),cpu[3]+cpu[4],rx,tx,disk


def health(before):
    now,total,idle,rx,tx,disk = current = counters()
    elapsed = max(.001,now-before[0])
    memory = {k:int(v)*1024 for k,v in re.findall(r'(MemTotal|MemAvailable):\s+(\d+)',value('/proc/meminfo'))}
    ram = memory['MemTotal']
    temp = value('/sys/class/thermal/thermal_zone0/temp')
    clock = value('/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq')
    raw = command('vcgencmd','get_throttled') if PI else ''
    flags = int(raw.partition('=')[2],16) if re.fullmatch('throttled=0x[0-9a-fA-F]+',raw) else None
    power = ('N/A' if flags is None else 'LOW' if flags&1 else 'OK (past low)' if flags&65536 else 'OK')
    rates = {name:[max(0,n-old)/elapsed for n,old in zip(numbers,before[5][name])]
             for name,numbers in disk.items() if name in before[5]}
    return dict(cpu=round(100*(1-(idle-before[2])/max(1,total-before[1])),1),rates=rates,
                ram=ram, used=ram-memory['MemAvailable'], load=os.getloadavg(),
                uptime=int(float(value('/proc/uptime').split()[0])),
                temperature=int(temp)/1000 if temp.isdigit() else None,
                mhz=int(clock)//1000 if clock.isdigit() else None, power=power, flags=flags,
                rx=max(0,rx-before[3])/elapsed,tx=max(0,tx-before[4])/elapsed),current


def datasets(data, live, mounted):
    result = []
    for spec in DATA['pair']:
        root = ROOT/spec['destination']
        src = 'desk:/'+spec['source'].replace(chr(92),'/').rstrip('/')
        key = backup.identity(src)
        pair = data.get('pairs',{}).get(str(root),{})
        if pair.get('identity') != key:
            pair = {}
        row = dict(source=spec['source'], root=str(root),enabled=spec['enabled'],
                   success=pair.get('success',{}), verified=False)
        for field in ('size','history','files','measured','last_file','last_time','last_size','latest','integrity','sync'):
            if field in pair:
                row[field] = pair[field]
        running = live.get('root') == str(root) and live.get('identity') == key
        if running:
            row.update({k:live[k] for k in ('size','files','measured') if k in live})
        state = 'DISABLED'
        if spec['enabled']:
            state = 'OFFLINE'
            if mounted:
                try:
                    row['verified'] = not backup.needs_initialization(root,src)
                    recent = pair.get('latest',{}).get('result')
                    if running:
                        state = LABEL.get(live.get('mode'),'ACTIVE')
                    elif recent and recent != 'OK':
                        state = recent
                    elif not row['verified']:
                        state = 'PENDING' if (root/'current').exists() else 'NEW'
                    elif pair.get('integrity') not in (None,'OK'):
                        state = pair['integrity']
                    elif pair.get('sync') not in (None,'OK'):
                        state = pair['sync']
                    else:
                        state = 'HEALTHY' if pair.get('integrity') == 'OK' else 'VERIFIED'
                except (OSError,RuntimeError,ValueError) as error:
                    state = 'ERROR'
                    row['problem'] = str(error)
        row['state'] = state
        result.append(row)
    return result


def warnings(snapshot):
    h = snapshot['health']
    for d in snapshot['devices']:
        if d['state'] != 'OK':
            yield d['state']+' '+d['mount']
        elif d['level']:
            severity = ('','WARNING','URGENT','CRITICAL')[d['level']]
            yield f"{severity} {d['mount']} {d['percent']}% full"
        if d.get('smart') is False:
            yield 'SMART failure '+d['mount']
    if h['flags'] and h['flags'] & 15:
        yield 'Active Pi power or throttling fault'
    if (h['temperature'] or 0) >= 75:
        yield 'High CPU temperature'
    for row in snapshot['pairs']:
        if row['state'] == 'BLOCKED':
            yield 'BLOCKED deletions: start-sync --review-deletions'
        elif row['state'] in ('ERROR','FAILED','MISMATCH','INCOMPLETE'):
            yield row['state']+' '+row['source']+' '+row.get('problem',row.get('latest',{}).get('reason',''))
    for name,j in snapshot['jobs'].items():
        if j['state']=='failed':
            yield name+' failed: journalctl -u '+name
    for name,t in snapshot['timers'].items():
        if t['state']=='active' and t['next'] and t['next'] < snapshot['now']-60:
            yield name+' timer overdue'
        if t['state']=='active' and t['configured'] != t['installed']:
            yield name+' schedule differs from configuration'


class Monitor:
    # Refresh expensive sources on their own clocks. The display loop never
    # opens an SSH connection, starts a unit or walks a mirror directory.
    def __init__(self):
        storage_thresholds(DATA)
        self.cache = {}
        self.previous = counters()

    def get(self,key,ttl,read):
        now = time.monotonic()
        if key not in self.cache or now-self.cache[key][0] >= ttl:
            self.cache[key] = now,read()
        return self.cache[key][1]

    def sample(self,force=False):
        if force:
            self.cache.clear()
        def metrics():
            stats,self.previous = health(self.previous)
            return stats
        timers,jobs = self.get('services',10,services)
        hardware = self.get('health',2,metrics)
        disks = self.get('disks',30,devices)
        for d in disks:
            if d['state']=='OK':
                disk = d['disk']
                d['read'],d['write'] = hardware['rates'].get(d['name'],(None,None))
                d['smart'],d['temperature'] = self.get('smart'+disk,600,lambda:smart(disk))
        data = telemetry.read(telemetry.STATE)
        live = telemetry.read(telemetry.LIVE)
        if live and not Path('/proc',str(live.get('pid'))).exists():
            live = {}
        pairs = datasets(data,live,disks[0]['state']=='OK')
        if not live:
            for name,job in jobs.items():
                if job['state'] in ('active','activating'):
                    live = dict(mode=job['mode'],phase=name)
                    break
        snapshot = dict(host=socket.gethostname(),now=time.time(),health={k:v for k,v in hardware.items() if k!='rates'},
                        devices=disks,timers=timers,jobs=jobs,pairs=pairs,live=live,
                        events=data.get('events',[]))
        snapshot['alerts'] = list(warnings(snapshot))
        return snapshot
