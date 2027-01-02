"""Pure calculations for repeatable benchmark reports and synthetic tests."""
from bisect import bisect_right
from collections import Counter, defaultdict
from math import ceil
from statistics import mean, median

from .dataset import MIB


def stats(values):
    """Use nearest-rank p95, including groups with a single oversized file."""
    ordered = sorted(values)
    if not ordered:
        return {}
    return dict(count=len(ordered), mean=mean(ordered), median=median(ordered),
                p95=ordered[ceil(.95*len(ordered))-1], maximum=ordered[-1])


def cooled(samples, idle):
    """Require a continuous three-minute tail within two degrees of idle."""
    if not samples:
        return False
    end = samples[-1]['seconds']
    last = end
    for row in reversed(samples):
        if (last-row['seconds'] > 6 or row['cpu_c'] is None or
                abs(row['cpu_c']-idle) > 2):
            return False
        last = row['seconds']
        if end-last >= 180:
            return True
    return False


def thermal(rows, elapsed, failed):
    """Integrate piecewise-constant samples, preserving irregular sample times.

    A five-minute mean can peak when either edge of the moving window
    crosses a reading. Test both sets of edges using a prefix integral.
    Missing coverage cannot qualify a run as thermally acceptable.
    """
    valid = [row for row in rows if row.get('cpu_c') is not None]
    times = [r['seconds'] for r in valid]
    temps = [r['cpu_c'] for r in valid]
    summary = stats(temps)
    peak = summary.get('maximum', 0)
    if failed or peak >= 75 or any(r.get('kernel_faults') for r in rows):
        return dict(grade='FAILED', temperatures=summary)
    if (elapsed < 300 or not valid or len(valid) != len(rows) or times[0] > 3 or
            any(b-a > 6 for a,b in zip(times, times[1:]+[elapsed])) or
            any(r.get('kernel_faults') is None for r in rows)):
        return dict(grade='INCONCLUSIVE', temperatures=summary)

    times[0] = 0
    areas = [0.]
    duration = Counter()
    bands = Counter()
    entries = Counter()
    previous = None
    for row, start, end in zip(rows, times, times[1:]+[elapsed]):
        areas.append(areas[-1]+(end-start)*row['cpu_c'])
        mode = row['mode']
        duration[mode] += end-start
        band = bisect_right((60,64,67,69,71,73), row['cpu_c'])
        bands[band] += end-start
        if mode != previous:
            entries[mode] += 1
        previous = mode

    def integral(t):
        index = bisect_right(times,t)-1
        return areas[index]+(t-times[index])*temps[index]

    edges = {300,elapsed}
    for t in times:
        if t >= 300:
            edges.add(t)
        if t+300 <= elapsed:
            edges.add(t+300)
    sustained = max((integral(t)-integral(t-300))/300 for t in edges)
    grade = 'MARGINAL'
    if not entries['COOLDOWN'] and entries['DRAIN'] < 2:
        if sustained <= 65 and peak < 69:
            grade = 'EXCELLENT'
        elif sustained <= 68 and peak < 73:
            grade = 'ACCEPTABLE'
    return dict(grade=grade, temperatures=summary, sustained_c=sustained,
                final_change_c=temps[-1]-temps[bisect_right(times, elapsed-300)-1],
                band_percent={str(k): v*100/elapsed for k,v in bands.items()},
                mode_seconds=dict(duration), mode_entries=dict(entries))


def summarize(files, pipeline, system, elapsed, failure):
    """Use committed files for goodput and total wall time for overlapping work."""
    completed = [r for r in files if 'committed' in r]
    published = sum(r['size'] for r in completed)
    groups = defaultdict(list)
    for row in completed:
        groups[row['name'].split('/')[0]].append(row['committed']-row['hash_start'])
    eta = []
    for row in pipeline:
        actual = elapsed-row['seconds']
        row['actual_remaining_s'] = None if failure else actual
        if not failure and row['eta_seconds'] is not None and row['eta_seconds'] > 0:
            error = row['eta_seconds']-actual
            row['eta_error_s'] = error
            eta.append(abs(error))
    stage_rates = {}
    concurrency = {}
    for stage in ('hash','transfer','verify'):
        # Combining overlapping windows avoids multiplying the elapsed cost
        # of a shared batch by its file count. The hash window is batch-wide.
        intervals = sorted((r[stage+'_start'], r[stage+'_end'], r['size'])
                           for r in files if stage+'_end' in r)
        busy = work = count = end = 0
        for start, finish, size in intervals:
            busy += max(0, finish-max(start,end))
            work += finish-start
            count += size
            end = max(end,finish)
        stage_rates[stage] = count / MIB / busy if busy else None
        if stage != 'hash':
            concurrency[stage] = work / busy if busy else None
    return dict(elapsed_s=elapsed, files=len(completed), published_bytes=published,
                published_mib_s=published/MIB/elapsed if elapsed else None,
                failure=failure, stage_mib_s=stage_rates, effective_workers=concurrency,
                file_seconds={group:stats(values) for group,values in groups.items()},
                eta_absolute_error_s=stats(eta), **thermal(system, elapsed, failure))


def render(summary):
    """Generate a compact report from sanitized numeric aggregates."""
    def number(value):
        return '--' if value is None else f'{value:.2f}'

    lines = [f"# Benchmark {summary['profile']}", '',
             f"**{summary['grade']}** · {summary['files']} committed files · "
             f"{summary['published_bytes']:,} bytes in {number(summary['elapsed_s'])} seconds",
             '', f"Verified and published throughput **{number(summary['published_mib_s'])} MiB/s**",
             '', '| Stage | Active MiB/s |', '| --- | ---: |']
    lines.extend(f'| {name} | {number(value)} |' for name,value in summary['stage_mib_s'].items())
    lines.extend(['', f"Peak CPU temperature {number(summary['temperatures'].get('maximum'))} °C",
                  f"Maximum five-minute mean {number(summary.get('sustained_c'))} °C",
                  f"Median absolute ETA error {number(summary['eta_absolute_error_s'].get('median'))} s",
                  '', '| Group | Files | Median seconds | p95 seconds |', '| --- | ---: | ---: | ---: |'])
    for group, row in summary['file_seconds'].items():
        lines.append(f"| {group} | {row['count']} | {number(row['median'])} | {number(row['p95'])} |")
    if summary['failure']:
        lines.extend(['', f"Stopped with {summary['failure']}. Partial measurements only."])
    return '\n'.join(lines)+'\n'
