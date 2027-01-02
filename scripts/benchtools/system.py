"""Read Linux counters without starting services, smartctl or a backup job."""
import json
from pathlib import Path
import platform
from time import time

from smart_collector import CACHE
from version import describe


def optional(path):
    """Preserve missing host features as unknown instead of manufacturing zeros."""
    try:
        return Path(path).read_text().strip('\x00\n ')
    except OSError:
        return None


def fields(path):
    """Read the numeric first column of procfs key/value counters."""
    return {key.rstrip(':'): int(value) for key, value, *_ in
            (line.split() for line in Path(path).read_text().splitlines())}


def environment(disk, filesystem):
    """Collect only comparable host properties, excluding account identifiers."""
    return dict(version=describe(), kernel=platform.release(), machine=platform.machine(),
                os=platform.freedesktop_os_release().get('PRETTY_NAME'),
                model=optional('/proc/device-tree/model') or platform.machine(),
                memory_kib=fields('/proc/meminfo')['MemTotal'],
                storage_model=optional(Path(disk)/'device/model'), filesystem=filesystem)


def counters(disk):
    """Take cumulative counters for a validated physical disk and all non-loopback NICs."""
    cpu = list(map(int, Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
    io = list(map(int, (Path(disk)/'stat').read_text().split()))
    net = [line.split(':', 1)[1].split() for line in
           Path('/proc/net/dev').read_text().splitlines()[2:] if line.split(':')[0].strip() != 'lo']
    vm = fields('/proc/vmstat')
    # Linux block stat counts sectors in units of 512 bytes even on 4K drives.
    return dict(ticks=sum(cpu), idle=cpu[3], iowait=cpu[4], busy_ms=io[9],
                read=io[2]*512, write=io[6]*512, swap_in=vm['pswpin'], swap_out=vm['pswpout'],
                rx=sum(int(row[0]) for row in net), tx=sum(int(row[8]) for row in net))


def rates(before, after, seconds):
    """Treat a reset or discontinuity as invalid evidence for the interval."""
    delta = {k: value-before[k] for k, value in after.items()}
    if seconds <= 0 or delta['ticks'] <= 0 or min(delta.values()) < 0:
        return {}
    return dict(cpu_percent=100*(1-(delta['idle']+delta['iowait'])/delta['ticks']),
                iowait_percent=100*delta['iowait']/delta['ticks'],
                disk_busy_percent=delta['busy_ms']/(seconds*10),
                **{k+'_per_s': delta[k]/seconds for k in ('read','write','swap_in','swap_out','rx','tx')})


def smart(mount, uuid):
    """Reuse a dated observation from the existing unprivileged SMART cache."""
    try:
        row = json.loads(CACHE.read_text())[str(mount)]
        last = row['last']
        if row['uuid'] == uuid:
            return dict(disk_c=last['temperature'], smart_age_s=max(0,time()-last['measured']))
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return {}


class LinuxSamples:
    """Receive the job guard's power, temperature and fault observations.

    The eventual launcher supplies a fault counter from its kernel watcher.
    Never infer a clean kernel log from a missing or inaccessible watcher.
    """
    def __init__(self, disk, mount, uuid, faults):
        self.disk, self.mount, self.uuid = disk, mount, uuid
        self.faults = faults
        self.previous = None
        self.next_smart = 0

    def __call__(self, elapsed, temperature, flags):
        """Combine interval rates with gauges for a single guard observation."""
        data = counters(self.disk)
        memory = fields('/proc/meminfo')
        frequency = optional('/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq')
        row = dict(cpu_c=temperature, power_flags=flags, kernel_faults=self.faults(),
                   load1=float(Path('/proc/loadavg').read_text().split()[0]),
                   cpu_khz=int(frequency) if frequency else None,
                   memory_used_kib=memory['MemTotal']-memory['MemAvailable'],
                   swap_used_kib=memory['SwapTotal']-memory['SwapFree'])
        if self.previous:
            then, prior = self.previous
            row.update(rates(prior, data, elapsed-then))
        self.previous = elapsed, data
        if elapsed >= self.next_smart:
            row.update(smart(self.mount, self.uuid))
            self.next_smart = elapsed+60
        return row
