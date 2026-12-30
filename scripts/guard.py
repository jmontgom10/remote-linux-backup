#!/usr/bin/python3
"""One guarded baseline copy. systemd stops the whole cgroup on failure."""
import sys, os, re, selectors, subprocess, time
from pathlib import Path
from settings import PI, DEVICES

# --- 1. Convert a fault into a service failure ---
# This supervisor runs for copy, verification and sync. FAILED means the guard
# exits unsuccessfully. systemd then stops remaining processes in the unit.
# Resuming requires a new invocation.
def check(ok, reason):
    if not ok:
        raise SystemExit('FAILED guard: ' + reason)

def output(*args):
    return subprocess.check_output(args, text=True, timeout=5).strip()

# --- 2. Check current hardware conditions ---
# Pi temperatures arrive in thousandths of a degree. The low four bits of
# get_throttled describe current conditions. Upper historical bits may stay set
# after a past event and should not block an otherwise healthy run.
def sensors(log):
    if not PI:
        return None, None
    temp = int(Path('/sys/class/thermal/thermal_zone0/temp').read_text())
    flags = output('vcgencmd','get_throttled')
    if log:
        print(f'CPU {temp/1000:.2f} C {flags}',flush=True)
    check(0 < temp < 75000, f'CPU {temp/1000:.2f} C')
    check(not (int(flags.split('=')[1],16) & 15), flags)
    return temp/1000,flags

# --- 3. Fingerprint each mount ---
# The UUID confirms the expected filesystem. The mount ID and device numbers
# help detect removal and reattachment even when the same filesystem returns. On
# the Pi, walk up the block device tree to include the USB device number when
# available.
def devices():
    result = []
    for device in DEVICES:
        mount = device['mount']
        uuid = output('findmnt','-nro','UUID','--mountpoint',mount)
        check(uuid and uuid==device['uuid'],f'Wrong drive at {mount}')
        result.append(output('findmnt','-nro','ID,MAJ:MIN','--mountpoint',mount))
        if PI:
            dev = Path('/dev/disk/by-uuid',uuid).resolve(strict=True)
            path = Path('/sys/class/block',dev.name).resolve(strict=True)
            for parent in path.parents:
                if (parent/'idVendor').exists():
                    result.append((parent,(parent/'devnum').read_text()))
                    break
    return result

# These kernel messages are system-wide. A reset on another USB device can
# therefore stop an otherwise healthy transfer. Review the kernel log before
# deciding whether a retry is safe.
fault = re.compile(r'under.?voltage|over.?current|usb .*disconnect|reset .*usb|I/O error|EXT4-fs (error|warning)|buffer i/o|offline device|error -[0-9]+|aborted journal',re.I)

# --- 4. Subscribe before starting the worker ---
# Follow new kernel messages only. Register both output pipes with one selector
# so a quiet transfer cannot prevent us from noticing a device fault. Save the
# original mount fingerprint before launching backup.py.
def guard():
    sel = selectors.DefaultSelector()
    kernel = subprocess.Popen(['journalctl','-k','-f','-n','0','-o','cat','--no-pager'],
                              stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    sel.register(kernel.stdout,selectors.EVENT_READ,'kernel')
    original = devices()
    sensors(True)
    check(kernel.poll() is None,'kernel monitor unavailable')
    os.environ['RCLONE_LOW_LEVEL_RETRIES']='1'
    args = sys.argv[1:] or ['copy']
    job = subprocess.Popen(['python3','-u',str(Path(__file__).with_name('backup.py')),*args],
                           stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    sel.register(job.stdout,selectors.EVENT_READ,'copy')

    # --- 5. Reassemble complete lines ---
    # A pipe read can split a word or return several messages at once. Keep
    # separate unfinished lines for the kernel and the worker. The copy label is
    # used for the worker in all modes.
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

            # --- 6. Confirm completion ---
            # Only the worker may close its pipe normally. Wait for its exit
            # status and sample the hardware once more before ending the journal
            # subscription.
            if not block:
                status = job.wait()
                sensors(True)
                check(devices()==original,'USB devices changed')
                kernel.terminate()
                # Preserve the worker's specific outcome for systemd. Never
                # turn a failed hardware check into a routine missed tick.
                return status

        # Timed checks also run when neither pipe produces data. Sample about
        # every three seconds but log normal readings only every thirty seconds.
        # A failed check stops the job regardless of the reporting interval.
        now = time.monotonic()
        if now >= poll:
            sensors(now>=report)
            check(devices()==original,'USB devices changed')
            poll = now+3
            if now>=report:
                report += 30

if __name__=='__main__':
    try:
        sys.exit(guard())
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        sys.exit(f'FAILED guard: {error}')
