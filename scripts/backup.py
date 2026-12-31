#!/usr/bin/python3

# --- Reading map ---
# Start with the __main__ block at the bottom to follow a command. It validates
# the whole plan, then calls run once per enabled pair. The helpers above run
# handle the storage rules and the two ways of launching rclone.
import fcntl, json, os, shutil, subprocess, sys, time, re
import hashlib
from pathlib import Path
from datetime import datetime, timezone

from settings import DATA, MOUNT, UUID, ROOT, PI, REMOTE, DELETION
from settings import PLAN, RETENTION, owner
import storage_checks
import moves
import checkpoints
import telemetry
from reconcile import reconcile, audit

# --- 1. Build the plan before changing any mirror ---
# Keep the TOML order so a failure tells the operator which pairs were reached.
# Check the shape of every entry, even disabled ones. Only enabled entries need
# valid paths on this installation.
def pairs():
    """Validate all configured pairs and return enabled destinations in order."""
    if PLAN:
        PLAN.executable()
        return PLAN.selected()
    data = DATA
    selected = []
    for p in data['pair']:
        require(set(p)=={'source','destination','enabled'} and type(p['enabled']) is bool,
                'Each pair needs source, destination and enabled')
        if not p['enabled']:
            continue

        # --- Windows to SFTP ---
        # A literal Windows path like D:\\Notes becomes desk:/D:/Notes. Reject
        # ambiguous components before rclone sees them. The desk alias is
        # created in the child environment below.
        src = p['source'].replace(chr(92),'/').rstrip('/')
        require(re.fullmatch(r'[A-Za-z]:/[^:*?"<>|]+',src) and
                all(x and x.rstrip(' .')==x for x in src.split('/')[1:]),'Use an absolute Windows folder')

        # --- Protect the destination tree ---
        # Each pair owns current, history and its state files. An ancestor pair
        # could otherwise archive or delete another pair's data. Resolve links
        # and parent traversal before checking containment and comparing every
        # earlier selection.
        # Joining an absolute path preserves it. Relative paths always
        # start at storage.root, regardless of the caller's working directory.
        raw = p['destination']
        require(isinstance(raw, str) and raw.strip() and '\x00' not in raw,
                f'Expected a nonempty Linux destination for {src}')
        path = Path(raw)
        if not path.is_absolute():
            require(path.parts and '\\' not in raw and ':' not in raw,
                    f'Invalid relative destination {raw!r}. Use a Linux subfolder under {ROOT}')
        root = ROOT / path
        require(root.resolve()==root and (root==ROOT or
                (root.is_relative_to(ROOT) and root.relative_to(ROOT).parts[0] not in
                 ('current','history') and all(not x.startswith('.') for x in root.relative_to(ROOT).parts))),
                f'Invalid destination {raw!r} for {src}. Use a directory under {ROOT} '
                'without symlinks, parent traversal, hidden folders or reserved current/history roots.')
        for other,_ in selected:
            require(not (root.is_relative_to(other) or other.is_relative_to(root)),
                    f'Overlapping destinations: {root} and {other}')
        selected.append((root,'desk:/'+src))
    require(selected,'No enabled pairs')
    return selected

# --- 2. Decide whether synchronization is permitted ---
# The marker binds a successful comparison to the SFTP host, login and source
# path. Its location supplies the destination identity. This is a record of a
# past check, not a checksum of the current contents.
def identity(src,root=None):
    """Bind baseline approval to the Windows host, account and source."""
    fields = [REMOTE['host'],REMOTE['user'],src]
    if PLAN:
        spec = next(p for p in DATA['pair'] if Path(p['destination'])==root)
        fields.extend([spec['name'],str(root),owner(root)['name'],owner(root)['uuid']])
    return json.dumps(fields)

def needs_initialization(root,src):
    """Distinguish a pending baseline from a conflicting or unsafe marker."""
    # Only an absent marker means "new or interrupted". A different host,
    # account or source might be a configuration mistake. Never erase that
    # evidence or merge a second source into an established mirror on startup.
    marker = root/'.verified'
    current = root/'current'
    require(root.resolve() == root and not current.is_symlink()
            and not (root/'history').is_symlink() and not marker.is_symlink(),
            f'Unsafe destination: {root}')
    if not marker.exists():
        # Bind partial copies to their original source as well. A subsequent
        # timer tick must not mix files from a newly configured account.
        pending = root/'.initializing'
        require(not pending.is_symlink() and (not pending.exists() or
                (pending.is_file() and pending.read_text()==identity(src,root))),
                f'Unfinished baseline identity mismatch at {root}. Review the configured source.')
        if PLAN and not pending.exists():
            require(not any(folder.is_dir() and any(folder.iterdir())
                            for folder in (current,root/'history',root/'.backup')),
                    f'Unrecognized backup at {root}. Review migration before adoption.')
        return True
    require(marker.is_file() and marker.read_text()==identity(src,root),
            f'Verification identity mismatch at {root}. Check the source and account before manual verification.')
    require(current.is_dir(), f'Verified mirror missing at {root}. Inspect it before manual recovery.')
    return False


def ready(root,src):
    """Require matching verification before allowing changes to the mirror."""
    require(not needs_initialization(root,src),f'Verify {root} first')


def pending_pairs(selected):
    """Check the whole plan before writing to any destination."""
    # Materialize the whole plan first. A conflict in the last pair must
    # stop startup before even the first unverified destination is created.
    return [(root,src) for root,src in selected if needs_initialization(root,src)]


def initialize(selected):
    """Copy and verify pending pairs without propagating deletions."""
    # Caller owns the run lock across both phases of every new pair. Reuse
    # the manual non-deleting copy and full comparison, including their
    # hardware protection, history and marker rules. Never call sync here.
    for root,src in pending_pairs(selected):
        print('Initializing',root,flush=True)
        if PLAN:
            drive()
        root.mkdir(parents=True,exist_ok=True)
        run(root,src,'copy')
        print('Verifying',root,flush=True)
        run(root,src,'verify')
        ready(root,src)


def scheduled(selected):
    """Finish pending baselines before synchronizing established pairs."""
    # The caller owns the global run lock. Verify every pending baseline
    # before authorizing any mirror deletions. A freshly verified tree
    # already matches Windows, so skip its redundant second transfer.
    pending = pending_pairs(selected)
    if pending:
        initialize(pending)
    for root,src in selected:
        ready(root,src)
    for root,src in selected:
        if (root,src) not in pending:
            print('Synchronizing',root,flush=True)
            run(root,src,'sync')

def require(ok, message):
    """Abort the operation when a safety invariant fails."""
    if not ok:
        raise RuntimeError(message)

# --- Check the actual mounted volume ---
# An ordinary directory can still exist when its disk is absent. Require an
# exact mount point and UUID match before opening any lock or creating
# directories on the destination.
_mounted = None


def drive(mount=None, expected=UUID):
    """Confirm that the expected filesystem occupies the mountpoint."""
    if PLAN and mount is None:
        global _mounted
        snapshot = storage_checks.preflight(PLAN)
        require(_mounted is None or snapshot==_mounted,'Storage changed during this operation')
        _mounted = snapshot
        return
    actual = subprocess.check_output(['findmnt','-nro','UUID','--mountpoint',str(mount or MOUNT)],text=True)
    require(expected and actual.strip() == expected, 'Wrong drive')

# --- 3. Choose a transfer engine ---
# Live Pi transfers and comparisons need the feedback loop. Import it here so
# inventories, dry runs and local tests use a plain subprocess. Capture stdout
# only for JSON inventories and let stderr reach the service journal.
def rc(*args, capture=False, inventory=None, removals=None, stdout=None):
    """Route sync through reconciliation and other commands to rclone."""
    # A mirror is a compound operation. Never let a fresh, unrestricted
    # source listing decide which existing files may be removed.
    if args[0] == 'sync':
        return reconcile(rclone, args, inventory, removals)
    return rclone(*args, capture=capture, stdout=stdout)


def rclone(*args, capture=False, stdout=None):
    """Select the protected Pi controller or a plain subprocess as appropriate."""
    if PLAN and args[0] in ('copy','sync') and '--dry-run' not in args:
        drive()
    if PI and args[0] in ('check','hashsum') and '--download' in args and '--dry-run' not in args:
        from adaptive import verify
        return verify(['rclone','--config','/dev/null','--retries','1',
                       '--checkers','1','--stats','0' if capture else '1m',
                       '--stats-log-level','NOTICE',*args], capture=capture, stdout=stdout)
    if PI and args[0] in ('copy','sync') and str(args[1]).startswith('desk:/') and '--dry-run' not in args:
        from adaptive import transfer
        return transfer(['rclone','--config','/dev/null','--retries','1',
            '--low-level-retries','1','--transfers','1','--checkers','2',
            '--multi-thread-streams','0','--stats','1m','--stats-log-level','NOTICE',*args])
    cmd = ['rclone','--config','/dev/null','--retries','1',
        '--transfers','2','--checkers','4','--stats','0' if capture else '1m','--stats-log-level','NOTICE',
        *args]
    if not capture and args[0] in ('copy','sync','check') and '--dry-run' not in args:
        status = telemetry.finish(telemetry.spawn(cmd,stdout=stdout))
        if status:
            raise subprocess.CalledProcessError(status,cmd)
        return
    return subprocess.run(cmd, check=True, text=True, stdout=subprocess.PIPE if capture else None).stdout

# Index relative names with size and timestamp. Only move candidates need
# a content hash. Normal comparisons remain rclone's responsibility.
def files(path):
    """Index relative file paths by size and modification timestamp."""
    listing = rc('lsjson','-R','--files-only',path,capture=True)
    return {item['Path']: (item['Size'], item['ModTime']) for item in json.loads(listing)}

# --- 4. Prune completed archive generations ---
# Use the later of the UTC name and the directory modification time. A copied
# file can carry a timestamp years older than its deletion. Leave symlinks and
# unrecognized names alone. Only successful syncs call this function.
def expire(history):
    """Remove old archive generations only after the retention window."""
    for folder in history.iterdir():
        if folder.is_symlink() or not folder.is_dir():
            continue
        try:
            archived = datetime.strptime(folder.name,'%Y%m%dT%H%M%S.%fZ').replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if time.time() - max(archived.timestamp(),folder.stat().st_mtime) > RETENTION*86400:
            shutil.rmtree(folder)

# --- 5. Process one destination under an exclusive lock ---
# The lock file can survive a reboot. The kernel lock on its open descriptor
# determines ownership and is released on exit, including exception paths.
class Blocked(RuntimeError):
    """No permission to apply this pair's deletion plan."""


class Busy(BlockingIOError):
    """Only lock acquisition may signal an expected scheduling collision."""


def acquire(lock):
    """Take an exclusive lock without queuing behind another operation."""
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise Busy('Another backup operation holds the lock') from None


def budget(count):
    """Clamp the permitted deletion count to the configured bounds."""
    return min(DELETION['maximum'], max(DELETION['minimum'], count * DELETION['percent'] // 100))


def review_id(root, src, incoming, existing, planned, removals):
    """Bind a one-time review token to both trees and the proposed removals."""
    # Include both inventories, verified moves and local file identities.
    # A replacement with the same name, size and timestamp still invalidates
    # the review. No persistent permission is left for future timer runs.
    targets = [(n, moves.stamp(moves.checked(root/'current', n))) for n in sorted(removals)]
    plan = [identity(src,root), str(root), owner(root)['uuid'], DELETION, incoming, existing, planned, targets]
    if PLAN:
        plan.append(DATA)
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


def run(root, src, mode, approval=None):
    """Record a single pair's outcome including exceptions and interruptions."""
    with telemetry.operation(root, identity(src,root), mode):
        return process_pair(root, src, mode, approval)


def process_pair(root, src, mode, approval):
    """Hold the pair lock through inventory, checks, changes and publication."""
    if PLAN:
        PLAN.executable()
        drive()
        needs_initialization(root,src)
    require(root.resolve() == root and root.is_dir(), 'Invalid destination')
    with (root/'.lock').open('a') as lock:
        acquire(lock)
        current, history, verified = root/'current', root/'history', root/'.verified'
        require(not current.is_symlink() and not history.is_symlink(), 'Unsafe destination')

        # --- Invalidate stale verification ---
        # Sync must begin with a matching marker. A new copy or comparison
        # removes it before doing any work. A failed comparison therefore cannot
        # leave an older success authorizing another sync.
        if mode in ('sync','audit','review','approve'):
            ready(root,src)
        else:
            pending = root/'.initializing'
            if mode == 'copy' or PLAN:
                require(not pending.is_symlink(), 'Unsafe initialization marker')
                if not pending.exists():
                    with pending.open('x') as stream:
                        stream.write(identity(src,root))
                else:
                    require(pending.is_file() and pending.read_text()==identity(src,root),
                            'Unfinished baseline identity mismatch. Inspect the source before manual verification.')
            verified.unlink(missing_ok=True)

        # --- Measure risk before scheduling removals ---
        # An empty listing can mean a missing source. Refuse it even if the
        # intended change was to remove everything. For 30 existing files the
        # limit is one. Replacing a file at the same path does not count as a
        # removal.
        telemetry.stage('Source listing')
        incoming = files(src)
        require(incoming, 'Empty source')
        telemetry.stage('Mirror listing')
        if mode == 'audit':
            # Do not create mirror directories, expire history or change
            # the baseline marker during an independent integrity check.
            local = files(current)
            telemetry.update(stage=None)
            telemetry.inventory(local)
            differences = audit(rclone, src, current, incoming, local)
            if differences:
                telemetry.update(result='MISMATCH', reason=f'{differences} differences')
            return differences
        if mode in ('copy','verify'):
            current.mkdir(exist_ok=True)
            history.mkdir(exist_ok=True)
        existing = files(current)
        if PLAN and mode in ('copy','sync','approve'):
            # The legacy writer retains displaced versions, so budget the
            # entire incoming size of new and metadata-changed files.
            additional = sum(info[0] for n,info in incoming.items() if existing.get(n)!=info)
            storage_checks.capacity(owner(root),additional)
        telemetry.update(stage=None)
        telemetry.inventory(existing)
        limit = budget(len(existing))
        missing = existing.keys() - incoming.keys()
        print(mode, len(incoming),'source files,',len(missing),'destination-only',flush=True)

        # --- Dispatch the requested operation ---
        # Both write modes save displaced versions under a fresh timestamp. Sync
        # also delays removals until after transfers and passes the limit to
        # rclone in case the source changes after our inventory. Verification
        # reads both sides and records success only after rclone exits cleanly.
        archive = history / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
        options = ['--backup-dir',archive,'--create-empty-src-dirs']
        if mode in ('sync','review','approve'):
            # Plan first so a large folder rename does not look like mass
            # deletion. Refuse the entire plan before moving even one file if
            # the unmatched originals exceed the existing safety threshold.
            planned = moves.plan(src, current, incoming, existing)
            remaining = len(missing) - len(planned)
            print(len(planned),'matched moves,',remaining,'unmatched deletions',flush=True)
            approved = missing - {old for old, *_ in planned}
            if mode == 'review' or (mode == 'sync' and remaining > limit):
                print(f'Proposed removals: {remaining}, automatic limit: {limit}', flush=True)
                names = sorted(approved)
                for name in (names if mode == 'review' else names[:20]):
                    print(f'{"Proposed" if mode == "review" else "Protected"}: {name!r}', flush=True)
                if mode != 'review' and remaining > 20:
                    print(f'{remaining-20} more. Use start-sync --review-deletions for all paths.')
            if mode == 'review':
                if remaining > limit:
                    return review_id(root, src, incoming, existing, planned, approved)
                return None
            if mode == 'approve':
                if remaining <= limit or approval != review_id(root, src, incoming, existing, planned, approved):
                    raise Blocked('Plan changed or invalid approval. Review again.')
                limit = remaining
                print(f'Approved {remaining} reviewed removals for this sync only.', flush=True)
            elif remaining > limit:
                telemetry.update(protected=sorted(approved)[:20], proposed=remaining, allowed=limit)
                raise Blocked(f'Deletion limit exceeded ({remaining} > {limit}). Pair unchanged. Run start-sync --review-deletions.')
            if PLAN:
                drive()
            history.mkdir(exist_ok=True)
            moves.apply(current, planned)
            telemetry.update(moved=len(planned), reused=sum(move[2][2] for move in planned))
            rc('sync',src,current,*options,'--delete-after','--max-delete',str(limit),
               inventory=incoming, removals=approved)
            if PLAN:
                drive()
            expire(history)
            telemetry.update(deleted=remaining)
            telemetry.inventory(incoming)
            telemetry.archive_size(history)
        else:
            if mode == 'copy':
                rc('copy',src,current,*options)
                if telemetry.enabled():
                    telemetry.inventory(existing | incoming)
                    telemetry.archive_size(history)
            else:
                checkpoints.compare(rc,files,[identity(src,root),owner(root)['uuid']],src,current,incoming,existing)
                if PLAN:
                    drive()
                # Publish the marker atomically. A power failure during
                # verification must leave a recognizable pending baseline.
                from tempfile import NamedTemporaryFile
                with NamedTemporaryFile(mode='w',dir=root,delete=False) as stamp:
                    stamp.write(identity(src,root))
                os.replace(stamp.name,verified)
                pending.unlink(missing_ok=True)
        print(mode,'completed',flush=True)

# --- 6. Command entry point ---
# Restrict new files to the service account. Supply the SFTP settings through
# the environment so subprocesses can use the desk alias without a shared rclone
# configuration. Disable remote shell commands on Windows.
def main(mode, token=None):
    """Validate the invocation, configure SFTP and serialize the selected plan."""
    os.umask(0o077)
    require(mode in ('copy','verify','sync','audit','ready','list','preview','review','approve',
                     'plan-init','initialize','scheduled','scheduled-audit'),'Invalid mode')
    if mode == 'approve':
        require(token and re.fullmatch(r'[1-9][0-9]*-[a-f0-9]{64}',token),'Invalid approval token')
        pair, approval = token.split('-')
    else:
        require(token is None, 'Unexpected argument')
    drive()
    # Installation creates storage.root. Listing a proposed configuration
    # before installation should neither require nor create that directory.
    if mode != 'list':
        os.chdir(ROOT)
    settings = dict(TYPE='sftp',HOST=REMOTE['host'],USER=REMOTE['user'],
        KEY_FILE=REMOTE['key'],KNOWN_HOSTS_FILE=REMOTE['known_hosts'],
        DISABLE_HASHCHECK='true',SHELL_TYPE='none')
    os.environ.update({'RCLONE_CONFIG_DESK_'+k:v for k,v in settings.items()})

    # Check every pair before the first sync writes anything. The list and ready
    # commands stop here, so their success says nothing about network
    # reachability.
    selected = pairs()
    if PLAN and mode not in ('list','preview'):
        # A conflicting binding on a later device must block the whole job
        # before the first pair can create directories or invalidate a marker.
        pending_pairs(selected)
    for root,src in selected:
        print(src,'->',root,flush=True)
        if mode in ('ready','sync','audit','review','approve'):
            ready(root,src)
    if mode == 'plan-init':
        # Only this explicit result requests startup of the guarded service.
        # Configuration, mount and identity errors never trigger a copy.
        pending = pending_pairs(selected)
        for root,_ in pending:
            print('Needs copy and verification:',root,flush=True)
        sys.exit(10 if pending else 0)
    if mode in ('list','ready'):
        sys.exit(0)

    # --- Serialize the whole plan ---
    # A waiting audit gets the next turn even under rapid sync schedules.
    # A sync meeting a running audit skips this tick without queuing work.
    if PLAN:
        require(not (ROOT/'.run-lock').is_symlink(),'Unsafe run lock')
    with (ROOT/'.run-lock').open('a') as lock:
        if mode in ('audit','scheduled-audit'):
            fcntl.flock(lock, fcntl.LOCK_EX)
        else:
            acquire(lock)
        if mode == 'scheduled':
            return scheduled(selected)
        if mode == 'scheduled-audit':
            if pending_pairs(selected):
                raise Busy('Waiting for initial verification before auditing')
            mode = 'audit'
        if mode == 'initialize':
            return initialize(selected)
        if mode == 'approve':
            require(int(pair) <= len(selected), 'Unknown pair. Review again.')
            root, src = selected[int(pair)-1]
            print('Applying reviewed sync for', root, flush=True)
            return run(root, src, mode, approval)
        differences = 0
        for index,(root,src) in enumerate(selected, 1):
            if mode=='copy':
                if PLAN:
                    drive()
                root.mkdir(parents=True,exist_ok=True)
            print('Processing',root,flush=True)
            if mode=='preview':
                rc('copy',src,root/'current','--dry-run','--create-empty-src-dirs')
            elif mode=='audit':
                differences += run(root,src,mode)
            elif mode=='review':
                digest = run(root,src,mode)
                if digest:
                    print(f'Review token: {index}-{digest}', flush=True)
            else:
                run(root,src,mode)
        require(not differences, f'Full checksum audit found {differences} differences')


def execute(mode, *args):
    """Translate known safety outcomes into distinct service exit codes."""
    # Only known, expected conditions get dedicated statuses. A checksum
    # mismatch, transport failure or unexpected I/O error remains a failure.
    try:
        main(mode, *args)
        return 0
    except Busy as error:
        print(f'SKIPPED {mode}: {error}', file=sys.stderr)
        return 75
    except Blocked as error:
        print(f'BLOCKED {mode}: {error}', file=sys.stderr)
        return 77
    except moves.SourceChanged as error:
        print(f'INCOMPLETE {mode}: {error}. Retry with a stable source.', file=sys.stderr)
        return 76
    except subprocess.CalledProcessError as error:
        print(f'FAILED {mode}: {error.cmd[0]} exited {error.returncode}', file=sys.stderr)
    except (OSError, RuntimeError, ValueError) as error:
        print(f'FAILED {mode}: {error}', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(execute(*sys.argv[1:]))
