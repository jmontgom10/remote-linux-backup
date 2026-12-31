"""Content-aware sync with a deletion list fixed before any file transfers."""
from contextlib import contextmanager
import errno
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import moves
import telemetry
import time
from settings import REMOTE, CHECK_CALENDAR


@contextmanager
def file_list(names):
    """Write an exact temporary path list and remove it after the operation."""
    # Raw lists treat spaces, leading # and wildcard characters literally.
    # An empty list must never turn into an unfiltered destructive operation.
    if not names or any('\n' in name or '\r' in name for name in names):
        raise RuntimeError('Invalid path list')
    with TemporaryDirectory() as folder:
        path = Path(folder) / 'files'
        path.write_text(''.join(name + '\n' for name in sorted(names)), encoding='utf-8')
        yield path


def inventory(rc, source, expected):
    """Reject a changed source and return folders to preserve during cleanup."""
    # Fetch folders too, so empty directories still present on Windows can
    # survive cleanup. Abort if even one file changed size, time or path.
    listing = json.loads(rc('lsjson', '-R', source, capture=True))
    actual = {item['Path']: (item['Size'], item['ModTime'])
              for item in listing if not item['IsDir']}
    if not actual or actual != expected:
        raise moves.SourceChanged('Source changed or became empty during inventory')
    return {item['Path'] for item in listing if item['IsDir']}


def source_hashes(rc, source, names):
    """Select local, Windows or SFTP hashing for the requested names."""
    if not source.startswith('desk:/'):
        return {n: moves.digest(moves.checked(Path(source), n)) for n in names}
    if REMOTE.get('track_moves', True):
        return moves.windows_hashes(source, names)

    # On SFTP-only accounts the server cannot execute PowerShell. A content
    # comparison then requires streaming candidate bytes to the Linux host.
    with file_list(names) as paths:
        output = rc('hashsum', 'sha256', source, '--download',
                    '--files-from-raw', paths, capture=True)
    result = {line[66:]: line[:64] for line in output.splitlines()}
    if result.keys() != set(names):
        raise RuntimeError('Incomplete SFTP checksum inventory')
    return result


def audit(rc, source, current, expected, existing):
    """Compare shared contents and report differences without modifying either tree."""
    # This pass has no copy or delete step. Compare all shared paths even
    # when a new or missing file already proves the trees differ. A source
    # change during the scan must not be reported as a clean verification.
    names = sorted(expected.keys() & existing.keys())
    telemetry.update(phase='Hashing source', compared=0, common=len(names))
    try:
        hashes = source_hashes(rc, source, names) if names else {}
    except moves.SourceChanged:
        raise
    except (RuntimeError, FileNotFoundError, subprocess.CalledProcessError):
        # On SFTP-only accounts confirm a changed inventory before treating
        # a generic read error as a source change.
        inventory(rc, source, expected)
        raise
    mismatches = []
    local_digest = moves.batch_digest()
    # The remote hashing pass has no reliable intermediate counters.
    # Start a fresh clock and byte budget for the shared mirror files,
    # clearing any SFTP-only download stats from the preceding phase.
    telemetry.update(phase='Comparing mirror', active=[], comparison_started=time.time(),
                     comparison_total=sum(existing[n][0] for n in names), comparison_bytes=0)
    completed = next_report = 0

    def report(block):
        """Accumulate hash bytes while limiting dashboard writes on small files."""
        # Called from the hash loop. Publish at most once every two seconds
        # even if several thousand tiny files finish during that interval.
        nonlocal completed, offset, next_report
        completed += block
        offset += block
        now = time.monotonic()
        if now >= next_report:
            telemetry.update(compared=index,checking=name,mismatches=len(mismatches),
                             comparison_bytes=completed,
                             active=[dict(name=name,bytes=offset,size=existing[name][0])])
            next_report = now+2

    for index,name in enumerate(names):
        offset = 0
        report(0)
        if local_digest(moves.checked(current, name), report) != hashes[name]:
            mismatches.append(name)
    telemetry.update(compared=len(names), comparison_bytes=completed,
                     active=[], checking=None, phase='Rechecking source')
    inventory(rc, source, expected)
    differences = [
        ('source only', sorted(expected.keys() - existing.keys())),
        ('mirror only', sorted(existing.keys() - expected.keys())),
        ('SHA-256 mismatch', mismatches),
    ]
    for reason, paths in differences:
        for name in paths[:20]:
            print(f'{reason}: {name!r}', flush=True)
    count = sum(len(paths) for _, paths in differences)
    telemetry.update(compared=len(names),mismatches=len(mismatches), differences=count,
                     missing=len(differences[0][1]),extra=len(differences[1][1]))
    print(f'SHA-256 audit: {len(names)} compared, {count} differences', flush=True)
    return count


def reconcile(rc, args, expected, removals):
    """Copy changed files before removing only the explicitly approved paths."""
    _, source, current, *options = args
    if not expected or removals is None or removals.intersection(expected):
        raise RuntimeError('Missing or unsafe sync plan')
    copy_options = options[:options.index('--delete-after')]
    inventory(rc, source, expected)

    # A byte-for-byte change can be invisible to a size/time comparison.
    # Check files that already have the right size. New and resized files
    # will be handled by the ordinary copy below. Hash before replacing so
    # --backup-dir can preserve the displaced content in the same generation.
    candidates = []
    # Periodic mode keeps cheap metadata comparisons and the independent
    # move checks. It never bypasses inventory or deletion safeguards.
    for name, (size, _) in expected.items():
        local = moves.checked(current, name)
        if CHECK_CALENDAR is None and local.is_file() and local.stat().st_size == size:
            candidates.append(name)
    if candidates:
        hashes = source_hashes(rc, source, candidates)
        local_digest = moves.batch_digest()
        changed = [n for n in candidates if hashes[n] != local_digest(current/n)]
        if changed:
            print('Content replacements:', len(changed), flush=True)
            with file_list(changed) as paths:
                rc('copy', source, current, *copy_options, '--ignore-times',
                   '--files-from-raw', paths)

    # Copy never deletes destination-only files. If the source disappears
    # during transfer, the second inventory prevents any removal pass.
    rc('copy', source, current, *copy_options)
    folders = inventory(rc, source, expected)
    if removals:
        for name in removals:
            moves.checked(current, name)
        with file_list(removals) as paths:
            rc(*args, '--files-from-raw', paths)

    # A filtered sync cannot reliably prune obsolete parents after moves.
    # rmdir can only remove empty directories, even if a new file arrives.
    for path in sorted(current.rglob('*'), reverse=True):
        if path.is_symlink() or not path.is_dir() or path.relative_to(current).as_posix() in folders:
            continue
        try:
            path.rmdir()
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                raise
