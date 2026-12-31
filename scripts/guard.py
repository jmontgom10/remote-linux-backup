#!/usr/bin/python3
"""Guard a backup job and supervise bounded retries of connection failures."""
import sys, os, re, selectors, subprocess, time
from pathlib import Path
from settings import PI, DEVICES, CONFIG, PLAN
import telemetry

# --- 1. Convert a fault into a service failure ---
# This supervisor runs for copy, verification and sync. FAILED means the guard
# exits unsuccessfully. systemd then stops remaining processes in the unit.
# Hardware faults always end this invocation, including while waiting to retry.
def check(ok, reason):
    """Turn a violated hardware invariant into an immediate guard failure."""
    if not ok:
        raise SystemExit('FAILED guard: ' + reason)

def output(*args):
    """Read one hardware utility result within a bounded wait."""
    return subprocess.check_output(args, text=True, timeout=5).strip()

# --- 2. Check current hardware conditions ---
# Pi temperatures arrive in thousandths of a degree. The low four bits of
# get_throttled describe current conditions. Upper historical bits may stay set
# after a past event and should not block an otherwise healthy run.
def sensors(log):
    """Check current Pi temperature and power flags independently of the worker."""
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
    """Fingerprint mount instances and USB connections for later comparisons."""
    result = []
    if PLAN:
        import storage_checks
        result.append(storage_checks.preflight(PLAN,credentials=False))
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
RETRY_DELAYS = (60,300,900)
HOLD = Path('/var/lib/linux-backup/sync-hold')
WAIT = Path('/run/linux-backup/retry.json')
TRANSPORT = re.compile(r'connection (?:refused|reset by peer|timed out)|no route to host|'
                       r'network is unreachable|i/o timeout|temporary failure in name resolution|'
                       r'broken pipe|connection lost|dial tcp.*no such host',re.I)
PERMANENT = re.compile(r'permission denied|authentication failed|host key|no space left|'
                       r'input/output error|read-only file system|checksum mismatch|corrupted on transfer',re.I)
FATAL = re.compile(r'^(ERROR|CRITICAL|FATAL|PANIC)\s*[: ]|Errors:\s+[1-9]')


def timer_active(name):
    """Check whether systemd currently has the named schedule armed."""
    return subprocess.run(['systemctl','is-active','--quiet',name],timeout=5).returncode==0


def worker_args(args):
    """Select scheduled behavior only for jobs associated with active timers."""
    # Manual, read-only, and approval commands keep their original gates.
    # A timer stays active while its oneshot is running, even over reboot.
    if args == ['sync'] and timer_active('backup.timer'):
        return ['scheduled']
    if args == ['audit'] and timer_active('backup-audit.timer'):
        return ['scheduled-audit']
    return args


def retry_delay(mode,status,network,attempt):
    """Return the next permitted transport delay or decline another attempt."""
    if (mode in ('scheduled','copy','verify','initialize') and status == 1
            and network and attempt < len(RETRY_DELAYS)):
        return RETRY_DELAYS[attempt]
    return None


def guard(args):
    """Supervise the worker, kernel stream and hardware throughout retries."""
    sel = selectors.DefaultSelector()
    kernel = subprocess.Popen(['journalctl','-k','-f','-n','0','-o','cat','--no-pager'],
                              stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    sel.register(kernel.stdout,selectors.EVENT_READ,'kernel')
    original = devices()
    sensors(True)
    check(kernel.poll() is None,'kernel monitor unavailable')
    os.environ['RCLONE_LOW_LEVEL_RETRIES']='1'
    config = CONFIG.read_bytes()
    def launch():
        """Start a worker only while the configuration and kernel watcher are intact."""
        check(CONFIG.read_bytes()==config,'Configuration changed during retry')
        check(kernel.poll() is None,'kernel monitor unavailable')
        process = subprocess.Popen(['python3','-u',str(Path(__file__).with_name('backup.py')),*args],
                                   stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        sel.register(process.stdout,selectors.EVENT_READ,'copy')
        return process
    job = launch()
    warned = None
    attempt = 0
    retry_at = None
    network = permanent = False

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
                    # Only a specific transport diagnostic followed by a
                    # failed worker permits a retry. A concurrent disk or
                    # authentication error always takes precedence.
                    permanent |= bool(PERMANENT.search(line))
                    transient = bool(TRANSPORT.search(line))
                    network |= transient
                    if FATAL.search(line) and not (transient or (network and 'Errors:' in line)):
                        check(False,line)

            # --- 6. Confirm completion ---
            # Only the worker may close its pipe normally. Wait for its exit
            # status and sample the hardware once more before ending the journal
            # subscription.
            if not block:
                status = job.wait()
                sel.unregister(job.stdout)
                job.stdout.close()
                sensors(True)
                check(devices()==original,'USB devices changed')
                delay = retry_delay(args[0],status,network and not permanent,attempt)
                if delay is not None:
                    # Leave no transfer running during backoff. Keep this
                    # service and its kernel monitor alive so stop-sync or
                    # stop-backup cancels the wait just like a live copy.
                    attempt += 1
                    retry_at = time.monotonic()+delay
                    print(f'RETRY {attempt}/{len(RETRY_DELAYS)} in {delay}s: connection failed',flush=True)
                    telemetry.save(WAIT,dict(pid=os.getpid(),mode=args[0],attempt=attempt,
                                             deadline=time.time()+delay))
                    continue
                if network and not permanent and status==1 and args[0]=='scheduled':
                    print('Connection retries exhausted. The next scheduled tick may try again.',flush=True)
                    status = 78
                kernel.terminate()
                # Preserve the worker's specific outcome for systemd. Never
                # turn a failed hardware check into a routine missed tick.
                return status

        # Timed checks also run when neither pipe produces data. Sample about
        # every three seconds but log normal readings only every thirty seconds.
        # A failed check stops the job regardless of the reporting interval.
        now = time.monotonic()
        if retry_at is not None and now >= retry_at:
            sensors(True)
            check(devices()==original,'USB devices changed during retry')
            if args[0]=='scheduled':
                check(timer_active('backup.timer'),'Schedule stopped during retry')
            print(f'Restarting {args[0]} after connection failure',flush=True)
            pending['copy'] = b''
            network = permanent = False
            retry_at = None
            WAIT.unlink(missing_ok=True)
            job = launch()
        if now >= poll:
            sensors(now>=report)
            check(devices()==original,'USB devices changed')
            # This independent loop can still warn when the worker is
            # blocked inside an SSH call. Warn once per period of inactivity.
            if retry_at is None:
                live = telemetry.read(telemetry.LIVE)
                if live.get('pid')==job.pid:
                    warning = telemetry.stalled(live,time.time())
                    if warning and warned!=live.get('progress_at'):
                        print('WARNING:',warning,flush=True)
                        warned = live['progress_at']
            poll = now+3
            if now>=report:
                report += 30

def supervise(args):
    """Keep safety holds across timer invocations and clean up retry state."""
    # Persist a safety hold across timer ticks and reboots. Only an
    # explicit stop-sync / start-sync cycle clears it after inspection.
    scheduled = args[0]=='scheduled'
    if scheduled and HOLD.exists():
        print('BLOCKED scheduled sync: inspect the last failure, then run stop-sync and start-sync.',flush=True)
        return 77
    try:
        status = guard(args)
    except (SystemExit,OSError,subprocess.SubprocessError,ValueError) as error:
        if scheduled:
            HOLD.write_text(str(error)[:240])
            print('Scheduled sync held until explicit restart.',flush=True)
        raise
    finally:
        if telemetry.read(WAIT).get('pid')==os.getpid():
            WAIT.unlink(missing_ok=True)
    if scheduled and status not in (0,75,76,77,78):
        HOLD.write_text(f'Worker exited {status}. Inspect journalctl -u backup.service')
        print('Scheduled sync held until explicit restart.',flush=True)
    return status


if __name__=='__main__':
    try:
        sys.exit(supervise(worker_args(sys.argv[1:] or ['copy'])))
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        sys.exit(f'FAILED guard: {error}')
