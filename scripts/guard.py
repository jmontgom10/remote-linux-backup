#!/usr/bin/python3
"""One guarded baseline copy. systemd stops the whole cgroup on failure."""
import sys, os, re, selectors, subprocess, time
from pathlib import Path

def check(ok, reason):
    if not ok:
        raise SystemExit('PAUSED: ' + reason)

def output(*args):
    return subprocess.check_output(args, text=True, timeout=5).strip()

def sensors(log):
    temp = int(Path('/sys/class/thermal/thermal_zone0/temp').read_text())
    flags = output('vcgencmd','get_throttled')
    if log:
        print(f'CPU {temp/1000:.2f} C {flags}',flush=True)
    check(0 < temp < 75000, f'CPU {temp/1000:.2f} C')
    check(not (int(flags.split('=')[1],16) & 15), flags)
    return temp/1000,flags

def devices():
    result = []
    for uuid, mount in [('68683945-aaf8-447a-a171-dbce970aa04a','/mnt/nas-storage'),
                        ('630f92c3-33f2-411b-a238-7de9ae784a3b','/mnt/playable-media')]:
        dev = Path('/dev/disk/by-uuid',uuid).resolve(strict=True)
        check(output('findmnt','-nro','SOURCE','--mountpoint',mount)==str(dev),mount)
        path = Path('/sys/class/block',dev.name).resolve(strict=True)
        usb = next(p for p in path.parents if (p/'idVendor').exists())
        result.append((path, (usb/'devnum').read_text()))
    return result

fault = re.compile(r'under.?voltage|over.?current|usb .*disconnect|reset .*usb|I/O error|EXT4-fs (error|warning)|buffer i/o|offline device|error -[0-9]+|aborted journal',re.I)
def guard():
    sel = selectors.DefaultSelector()
    kernel = subprocess.Popen(['journalctl','-k','-f','-n','0','-o','cat','--no-pager'],
                              stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    sel.register(kernel.stdout,selectors.EVENT_READ,'kernel')
    original = devices()
    sensors(True)
    check(kernel.poll() is None,'kernel monitor unavailable')
    os.environ['RCLONE_LOW_LEVEL_RETRIES']='1'
    job = subprocess.Popen(['python3','-u',str(Path(__file__).with_name('backup.py')),sys.argv[1] if len(sys.argv)>1 else 'copy'],
                           stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    sel.register(job.stdout,selectors.EVENT_READ,'copy')
    pending = dict(kernel=b'',copy=b'')
    report = time.monotonic()+30
    poll = time.monotonic()+3
    while True:
        for key,_ in sel.select(1):
            kind = key.data
            block = os.read(key.fd,65536)
            check(block or kind=='copy','lost kernel monitor')
            lines = (pending[kind]+block).split(b'\n')
            pending[kind] = lines.pop()
            for raw in lines:
                line = raw.decode(errors='replace')
                if kind=='kernel':
                    check(not fault.search(line),line)
                else:
                    print(line,flush=True)
                    check(not re.search(r'^(ERROR|CRITICAL|FATAL|PANIC)\s*[: ]|Errors:\s+[1-9]',line),line)
            if not block:
                check(job.wait()==0,'copy failed')
                sensors(True)
                check(devices()==original,'USB devices changed')
                kernel.terminate()
                return
        now = time.monotonic()
        if now >= poll:
            sensors(now>=report)
            check(devices()==original,'USB devices changed')
            poll = now+3
            if now>=report:
                report += 30

if __name__=='__main__':
    guard()


