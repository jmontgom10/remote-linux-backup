"""Read-only Pi safety checks independent of the installed backup configuration."""
from pathlib import Path
import subprocess
import re

# Both service and supervised benchmark guards consume this same fault list.
fault = re.compile(r'under.?voltage|over.?current|usb .*disconnect|reset .*usb|I/O error|EXT4-fs (error|warning)|buffer i/o|offline device|error -[0-9]+|aborted journal',re.I)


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
def sensors(log,run=output):
    """Check current Pi temperature and power flags independently of the worker."""
    temp = int(Path('/sys/class/thermal/thermal_zone0/temp').read_text())
    flags = run('vcgencmd','get_throttled')
    if log:
        print(f'CPU {temp/1000:.2f} C {flags}',flush=True)
    check(0 < temp < 75000, f'CPU {temp/1000:.2f} C')
    check(not (int(flags.split('=')[1],16) & 15), flags)
    return temp/1000,flags
