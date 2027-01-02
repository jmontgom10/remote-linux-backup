"""Supervise one fresh HDD baseline. No service control or general hold override."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import signal
import stat
from statistics import median
import subprocess
import threading
import time
import tomllib

import catalog
from catalog.connection import require
from engine.inventory import Source, catalog_rows
from engine.recovery import Job
from engine.staging import flush
from hardware import sensors, fault
from storage_checks import capacity, preflight
from storage_plan import parse

from .analysis import cooled
from .dataset import SEED, SOURCE, inventory
from .profiles import DESTINATION, HOLD, MOUNT, RESULTS, profile
from .reader import Reader
from .recording import Recorder
from .system import LinuxSamples, environment

TARGET = DESTINATION/'B01'
PRIOR_TRIP = b'FAILED guard: CPU 75.21 C'


def trip_identity():
    """Pin this one historical trip. Any new hold, removal or edit stops B01."""
    info = HOLD.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 26
            and HOLD.read_bytes().rstrip(b'\n') == PRIOR_TRIP, 'Unrecognized safety hold')
    return info.st_dev,info.st_ino,info.st_mtime_ns,info.st_ctime_ns


def configuration(raw):
    """Use the private photos connection and HDD identity without modifying the file."""
    require(len(raw['storage']) == 1 and raw['storage'][0]['mount'] == str(MOUNT)
            and raw['storage'][0]['root'] == str(DESTINATION.parents[1])
            and raw['remote']['host'].lower() == 'montgomery-desk'
            and raw['integrity']['source_hash_method'] == 'windows'
            and raw['monitor']['raspberry_pi'] is True, 'Unexpected development settings')
    settings = profile('B01')
    disk = dict(raw['storage'][0], io_policy=settings.pop('io_policy'))
    require(disk['minimum_free_gib'] >= 100, 'HDD reserve must be at least 100 GiB')
    spec = dict(name='benchmark-b01', source=SOURCE, destination=str(TARGET), enabled=True)
    integrity = dict(raw['integrity'], hash_workers=settings.pop('hash_workers'))
    return parse(dict(schema_version=2, remote=raw['remote'], storage=[disk], pair=[spec],
                      monitor=dict(raspberry_pi=True), pipeline=settings, integrity=integrity,
                      scrub=dict(enabled=False)))


def manifest(source, expected):
    """Authenticate the sibling manifest against the digest supplied from Windows."""
    data = subprocess.check_output(['rclone','--config','/dev/null','--retries','1',
                                    'cat',source.root+'.manifest.json','--count','524288'],
                                   env=source.env,timeout=45)
    require(sha256(data).hexdigest() == expected, 'Unexpected Windows manifest')
    doc = json.loads(data)
    require(doc['seed'] == SEED and {n:r['size'] for n,r in doc['files'].items()} == inventory()
            and all(re.fullmatch('[0-9a-f]{64}',r['sha256']) for r in doc['files'].values()),
            'Unexpected benchmark layout')
    return doc['files']


@contextmanager
def kernel():
    """Subscribe before preparing the target. Losing the watcher is a hard fault."""
    failed = threading.Event()
    with subprocess.Popen(['journalctl','-k','-f','-n','0','-o','cat','--no-pager'],
                          stdout=subprocess.PIPE,stderr=subprocess.STDOUT) as proc:
        def follow():
            try:
                for line in proc.stdout:
                    if fault.search(line.decode(errors='replace')):
                        break
            finally:
                failed.set()

        watcher = threading.Thread(target=follow,daemon=True)
        watcher.start()
        try:
            yield failed
        finally:
            proc.terminate()
            watcher.join(3)


class IsolatedB01(Job):
    """Production Job still rejects every hold. This subclass requires the pinned one."""
    def check_hold(self):
        require(self.root == TARGET and self.spec['source'] == SOURCE and
                self.spec['name'] == 'benchmark-b01' and self.observer is not None,
                'B01 authorization cannot apply to another pair')
        self.authorize()


def idle(check):
    """Observe the actual idle temperature for three continuous minutes."""
    # Measure an idle minute separately from the confirmation interval.
    # A single sample immediately after SSH setup can be several degrees
    # warmer than the actual resting temperature on a passively cooled Pi.
    print('B01 measuring one minute of idle temperature',flush=True)
    readings = []
    for _ in range(20):
        check()
        readings.append(sensors(False)[0])
        time.sleep(3)
    baseline = median(readings)
    print(f'B01 waiting for stable idle near {baseline:.1f} C',flush=True)
    rows = []
    start = time.monotonic()
    while time.monotonic()-start < 420:
        check()
        temp = sensors(False)[0]
        rows.append(dict(seconds=time.monotonic()-start,cpu_c=temp))
        if cooled(rows, baseline):
            print(f'Idle confirmed at {temp:.1f} C',flush=True)
            return
        time.sleep(3)
    raise RuntimeError('Idle conditions not established')


def run(deadline, digest):
    """Require explicit, time-limited B01 authorization and a new catalog."""
    remaining = deadline-time.time()
    require(300 < remaining <= 7200 and re.fullmatch('[0-9a-f]{64}',digest),
            'Expected SHA-256 manifest and UTC stop epoch within two hours')
    end = time.monotonic()+remaining
    original = trip_identity()
    os.umask(0o077)

    def expire(*_):
        raise TimeoutError('B01 stop deadline')

    signal.signal(signal.SIGALRM,expire)
    signal.alarm(int(remaining))
    with kernel() as failed:
        def check():
            """Use both clocks so an NTP adjustment cannot extend permission."""
            if time.time() >= deadline or time.monotonic() >= end:
                expire()
            require(not failed.is_set(), 'Kernel monitor failed or hardware fault')
            require(original == trip_identity(), 'Production hold changed')

        config = configuration(tomllib.loads((Path.home()/'photos-plan.toml').read_text(
            encoding='utf-8-sig')))
        spec = config.data['pair'][0]
        device = config.storage[0]
        mounts = preflight(config)
        require(not os.path.lexists(TARGET) and not os.path.lexists(DESTINATION),
                'A fresh, isolated benchmark directory is required')
        require(DESTINATION.parent.is_dir() and DESTINATION.parent.resolve()==DESTINATION.parent,
                'Missing development root')
        capacity(device,sum(inventory().values()))
        disks = [Path('/sys/dev/block')/key[4:] for key in mounts[device['name']][1]
                 if key.startswith('dev:')]
        require(len(disks)==1, 'Expected one physical HDD')
        disk = disks[0].resolve(strict=True)
        usb = next(parent/'devnum' for parent in disk.parents if (parent/'idVendor').exists())
        connection = usb.read_text()
        fs = subprocess.check_output(['findmnt','-nro','FSTYPE','--mountpoint',str(MOUNT)],
                                     text=True,timeout=5).strip()
        host = environment(disk,fs)
        # The USB enclosure can expose only EXTERNAL_USB through sysfs.
        # Resolve the udev-backed model for the same preflight disk number.
        devices = json.loads(subprocess.check_output(
            ['lsblk','-J','-d','-o','NAME,MAJ:MIN,MODEL'],timeout=5))['blockdevices']
        models = [d['model'] for d in devices if d['name']==disk.name and
                  'dev:'+d['maj:min'] in mounts[device['name']][1]]
        require(len(models)==1 and (models[0] or '').upper().startswith('TOSHIBA '),
                'Unexpected benchmark disk')
        host['storage_model'] = models[0]
        require(not RESULTS.is_symlink() and RESULTS.resolve()==RESULTS, 'Redirected results')
        source = Source(config.data,spec)
        sensors(False)
        idle(check)
        files = manifest(source,digest)
        sizes = inventory()
        reader = Reader(source.worker,sizes,check)
        with reader.connected():
            # Confirm binary framing and the remote reader's clean exit before
            # creating any directories on the HDD.
            from io import BytesIO
            sample = BytesIO()
            reader.transfer('small/0000.bin',sample)
            require(sha256(sample.getvalue()).hexdigest()==files['small/0000.bin']['sha256'],
                    'Reader probe checksum mismatch')
            probe = reader.query({'small/0000.bin':65536})
            require(probe['small/0000.bin'].size==65536,'Reader probe failed')
            check()
            require(preflight(config)==mounts and usb.read_text()==connection,'Storage changed')
            sensors(False)
            DESTINATION.mkdir()
            TARGET.mkdir()
            remote = config.data['remote']
            binding = catalog.Binding(catalog.uid(),spec['name'],'primary',remote['host'],
                                      remote['user'],SOURCE,device['name'],device['uuid'],str(TARGET))
            catalog.create(binding)

            def scan():
                """Require an exact source inventory even on the first scan."""
                incoming, folders = source.scan()
                require({n:v.size if v else None for n,v in incoming.items()} == sizes
                        and folders == {n.split('/')[0] for n in sizes}, 'Source inventory changed')
                return incoming,folders

            job = IsolatedB01(config,spec,binding,scan,reader,reader.transfer)
            job.authorize = check
            source.worker.cancel = job.budget.cancel

            def faults():
                check()
                capacity(device)
                return int(usb.read_text()!=connection)

            sampler = LinuxSamples(disk,str(MOUNT),device['uuid'],faults)
            recorder = Recorder('B01',files,sampler)
            reader.check = job.guard
            with recorder.capture(job,RESULTS,host) as root:
                print('Recording B01 in',root,flush=True)
                last = [0]
                def progress(row):
                    """Preserve all observations while bounding terminal output."""
                    recorder.report(row)
                    if time.monotonic() >= last[0] or row['percent']==100:
                        print(f"B01 {row['completed_files']}/1093 committed "
                              f"{row['percent']:.2f}% CPU {row['temperature']} C "
                              f"{row['mode']} ETA {row['eta_seconds']}",flush=True)
                        last[0] = time.monotonic()+60
                job.report = progress
                require(job.run(), 'No committed benchmark generation')
                check()
                sensors(False)
                rows,token = catalog_rows(TARGET,spec,remote,device)
                require(token and {n:r.digest.hex() for n,r in rows.items()} ==
                        {n:r['sha256'] for n,r in files.items()}, 'Committed manifest mismatch')
                require(not faults(), 'Storage connection changed')
                for directory in (TARGET/'.backup',TARGET,DESTINATION,DESTINATION.parent):
                    flush(directory)
                check()
            print((root/'report.md').read_text(),flush=True)
    signal.alarm(0)
