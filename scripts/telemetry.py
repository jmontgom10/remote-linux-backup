"""Publish observations without granting the dashboard control over transfers."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

STATE = Path('/var/lib/linux-backup/status.json')
LIVE = Path('/run/linux-backup/live.json')
_active = None
_lock = threading.RLock()
STALL_SECONDS = 60


def read(path):
    """Return a snapshot dictionary or an empty fallback for unreadable data."""
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(path, data):
    """Replace a private snapshot atomically without making reporting mandatory."""
    # Replace a complete private snapshot in one rename. Status reporting
    # is best effort: a full state volume must never abort a guarded copy.
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', delete=False) as stream:
            tmp = Path(stream.name)
            json.dump(data, stream)
        tmp.replace(path)
    except (OSError, ValueError, TypeError):
        if tmp:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def update(**fields):
    """Publish a snapshot while separating real progress from heartbeats."""
    with _lock:
        if _active is not None:
            now = time.time()
            # Sensor updates and repeated stats can continue indefinitely
            # during a stall. Only changed work counters advance this clock.
            counters = ('phase','bytes','checks','compared','comparison_bytes','transfers')
            if any(k in fields and fields[k]!=_active.get(k) for k in counters):
                _active['progress_at'] = now
            _active.update(fields, updated=now)
            save(LIVE, _active)


def stage(label, done=0, total=None, started=None, name=None, **details):
    """Expose inventory progress without borrowing comparison byte counters."""
    if _active is None:
        return
    now = time.time()
    started = now if started is None else started
    previous = _active.get('stage') or {}
    # Retrying a batch is not progress. Keep the timestamp until another
    # batch completes, or until the worker enters a different stage.
    changed = previous.get('started')!=started or previous.get('done')!=done
    progress = now if changed else _active.get('progress_at',now)
    update(phase=label,progress_at=progress,
           stage=dict(label=label,done=done,total=total,started=started,name=name,**details))


def stalled(live, now):
    """Return a warning after a minute without reported work, never kill a job."""
    age = int(now-live.get('progress_at',now))
    if age>=STALL_SECONDS:
        return f"No reported progress for {age}s during {live.get('phase','operation')}"


def record(event):
    """Store recent events and retain each operation's last successful time."""
    # The worker holds the global run lock. Keep the latest success for
    # each operation separately so a busy sync timer cannot evict a weekly
    # audit or a one-time baseline from the last-success display.
    data = read(STATE)
    pairs = data.setdefault('pairs', {})
    pair = pairs.setdefault(event['root'], {})
    if pair.get('identity') != event['identity']:
        pair.clear()
    pair['identity'] = event['identity']
    pair['latest'] = event
    for key in ('size','files','history','archive_stamp','measured','last_file','last_time','last_size'):
        if key in event:
            pair[key] = event[key]
    if event['result'] == 'OK':
        pair.setdefault('success', {})[event['mode']] = event['end']
    if event['mode'] in ('verify','audit'):
        pair['integrity'] = event['result']
    if event['mode'] == 'sync':
        pair['sync'] = event['result']
    data['events'] = [event, *data.get('events', [])[:99]]
    save(STATE, data)


@contextmanager
def operation(root, identity, mode):
    """Scope live reporting and final outcome recording to one supervised pair."""
    global _active
    # Only instrument real supervised jobs. Review, dry runs and unit tests
    # outside a service cannot alter the server's status records.
    if mode == 'review' or os.getenv('STATE_DIRECTORY') != str(STATE.parent):
        yield
        return
    _active = dict(root=str(root), identity=identity, pid=os.getpid(),
                   mode='sync' if mode == 'approve' else mode, start=time.time())
    update(phase='Inventory')
    try:
        yield
    except BaseException as error:
        result = {'Blocked':'BLOCKED','SourceChanged':'INCOMPLETE','Busy':'SKIPPED',
                  'CalledProcessError':'FAILED'}.get(type(error).__name__, 'FAILED')
        reason = (f'{error.cmd[0]} exited {error.returncode}' if isinstance(error, subprocess.CalledProcessError)
                  else str(error)[:240])
        update(result=result, reason=reason)
        raise
    finally:
        with _lock:
            event = _active
            _active = None
            event.setdefault('result','OK')
            event['end'] = time.time()
            try:
                record(event)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                print('WARNING: unable to update status history', file=sys.stderr)
            save(LIVE, {})


def enabled():
    """Return whether a supervised job is currently publishing observations."""
    return _active is not None


def inventory(listing):
    """Record logical mirror bytes and file count from the existing inventory."""
    if _active is not None:
        update(size=sum(v[0] for v in listing.values()), files=len(listing), measured=time.time())


def archive_size(history):
    """Refresh retained byte totals only after the archive generation changes."""
    # Scan only on a new archive generation or expiry. The dashboard never
    # walks the trees. Do not follow links or report partial sizes as zero.
    if _active is None:
        return
    try:
        stamp = history.stat().st_mtime_ns
        previous = read(STATE).get('pairs',{}).get(str(history.parent),{})
        if previous.get('archive_stamp') == stamp and 'history' in previous:
            update(history=previous['history'], archive_stamp=stamp)
            return
        def failed(error):
            """Reject incomplete directory totals if any subtree cannot be read."""
            raise error
        total = sum((Path(folder)/name).lstat().st_size
                    for folder,_,names in os.walk(history,onerror=failed) for name in names)
        update(history=total, archive_stamp=stamp)
    except (OSError, AttributeError):
        pass


def log_line(line):
    """Translate selected rclone JSON fields into safe dashboard observations."""
    # Accept only selected rclone fields. In particular never store command
    # lines, SSH settings or control endpoint credentials.
    item = json.loads(line)
    stats = item.get('stats')
    if stats:
        fields = {k:stats.get(k) for k in ('bytes','totalBytes','speed','eta','transfers','totalTransfers','errors')}
        active = stats.get('transferring') or []
        if 'checks' in stats:
            fields['checks'] = stats['checks']
        fields['active'] = [{k:f.get(k) for k in ('name','size','bytes','percentage')} for f in active]
        update(**fields)
        return
    msg = item.get('msg','')
    if msg.startswith('Copied') and item.get('object'):
        with _lock:
            if _active is not None:
                key = 'added' if 'new' in msg else 'modified'
                _active[key] = _active.get(key,0)+1
                _active.update(last_file=item['object'],last_time=time.time(),last_size=item.get('size'))
                if not item.get('size'):
                    path = Path(_active['root'])/'current'/item['object']
                    if not Path(item['object']).is_absolute() and '..' not in path.parts:
                        try:
                            _active['last_size'] = path.lstat().st_size
                        except OSError:
                            pass
        return
    level = item.get('level','info')
    if level not in ('info','debug'):
        prefix = 'ERROR' if level in ('critical','error','alert','emergency') else 'NOTICE'
        print(f"{prefix}: {item.get('object','')} {msg}",flush=True)


def spawn(cmd, **kwargs):
    """Start a child with an independent status pipe in supervised operations."""
    # A dedicated pipe drains JSON independently of the ten-second thermal
    # controller. No network endpoint is exposed to the dashboard.
    if _active is None:
        return subprocess.Popen(cmd, **kwargs)
    # A sync can launch several rclone processes. Clear the previous
    # controller sample before the next process reports its own progress.
    comparing = '--download' in cmd
    update(phase='Full comparison' if comparing else 'Transfer', active=[],
           duty=_active.get('duty') if comparing else None,
           thermal=_active.get('thermal','N/A') if comparing else 'N/A',
           measured_bps=None,window_seconds=None,limit=None,speed=None,
           bytes=None,totalBytes=None,eta=None,transfers=0,totalTransfers='--')
    proc = subprocess.Popen([*cmd,'--use-json-log','--log-level','INFO','--stats','2s'],
                            stderr=subprocess.PIPE, **kwargs)
    def drain():
        """Consume stderr until EOF without competing with the match stream."""
        with proc.stderr:
            for line in proc.stderr:
                try:
                    log_line(line)
                except (ValueError, TypeError, AttributeError, KeyError):
                    print(line.decode(errors='replace').rstrip(), flush=True)
    proc.reporter = threading.Thread(target=drain, daemon=True)
    proc.reporter.start()
    return proc


def finish(proc):
    """Wait for both process exit and the last buffered status record."""
    status = proc.wait()
    if hasattr(proc,'reporter'):
        proc.reporter.join()
    return status
