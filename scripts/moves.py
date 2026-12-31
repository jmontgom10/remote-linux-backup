"""Plan and apply content-verified moves within one Linux mirror."""
import base64
from collections import defaultdict, deque
import ctypes
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

import telemetry

from settings import PI, REMOTE


# --- 1. Hash Windows candidates where they live ---
# The SFTP backend cannot ask Windows for checksums in shell_type=none mode.
# Send one fixed PowerShell program over OpenSSH instead. Only base64 JSON
# travels on stdin. File names are data, never interpolated into shell code.
# Echo the index alongside each digest so an incomplete reply fails closed.
class SourceChanged(RuntimeError):
    """The current inventory became stale before checksums were complete."""


# The Windows worker runs in its own powershell.exe. A native timer can
# end that process even while its main thread is blocked reading a broken
# SSH pipe. Give the caller a few more seconds to receive exit code 124.
WATCHDOG = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -TypeDefinition @'
using System.Threading;
public static class BatchDeadline {
    static Timer timer;
    public static void Start(int ms) {
        timer = new Timer(_ => System.Environment.Exit(124), null, ms, -1);
    }
}
'@
[BatchDeadline]::Start(DEADLINE_MS)
"""
MAX_FILES = 250
MAX_WIRE_BYTES = 64 * 1024
RETRY_WAITS = (2, 5)

HASH_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    $bytes = [Convert]::FromBase64String([Console]::In.ReadLine())
    $paths = ConvertFrom-Json -InputObject ([Text.Encoding]::UTF8.GetString($bytes))
    $sha = [Security.Cryptography.SHA256]::Create()
    $i = 0
    foreach ($p in $paths) {
        try {
            $stream = [IO.File]::OpenRead($p)
        } catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] {
            [Console]::WriteLine(('MISSING {0}' -f $i))
            exit 42
        }
        try {
            $digest = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '')
        } finally {
            $stream.Dispose()
        }
        [Console]::WriteLine(('{0} {1}' -f $i,$digest))
        $i++
    }
    $sha.Dispose()
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
"""


def windows_hashes(source, names):
    """Compute source SHA-256 without sending file contents through SSH."""
    return windows_query(source, names, HASH_SCRIPT)


def batches(source, names):
    """Yield paths and their exact Base64 JSON line within both limits."""
    base = source.removeprefix('desk:/').replace('/', chr(92))
    # JSON string escaping can expand a path. Count serialized bytes,
    # including brackets and commas, then account for 4:3 Base64 padding
    # and one newline. Never split a name or use it as PowerShell code.
    capacity = ((MAX_WIRE_BYTES-1)//4)*3
    group,parts,length = [],[],2
    for name in names:
        part = json.dumps(base + chr(92) + name.replace('/', chr(92))).encode()
        if len(part)+2 > capacity:
            raise ValueError('Single Windows path exceeds the SSH request limit')
        if group and (len(group)>=MAX_FILES or length+1+len(part)>capacity):
            yield group,base64.b64encode(b'['+b','.join(parts)+b']')+b'\n'
            group,parts,length = [],[],2
        length += len(part)+bool(parts)
        parts.append(part)
        group.append(name)
    if group:
        yield group,base64.b64encode(b'['+b','.join(parts)+b']')+b'\n'


def windows_query(source, names, script):
    """Collect verified batches in order and retry only transient failures."""
    requests = list(batches(source,names))
    count = sum(len(group) for group,_ in requests)
    hashing = script == HASH_SCRIPT
    phase = 'Windows SHA-256' if hashing else 'Windows metadata'
    # A single large audio project can take minutes to hash. Metadata
    # requests do not read the contents and have a much shorter budget.
    timeout = 3600 if hashing else 90
    program = WATCHDOG.replace('DEADLINE_MS',str(timeout*1000))+script
    program = base64.b64encode(program.encode('utf-16le')).decode()
    cmd = [
        'ssh', '-F', '/dev/null', '-T', '-oBatchMode=yes', '-oIdentitiesOnly=yes',
        '-oStrictHostKeyChecking=yes', '-oConnectTimeout=10',
        '-oServerAliveInterval=15', '-oServerAliveCountMax=3',
        '-oUserKnownHostsFile="' + REMOTE['known_hosts'] + '"',
        '-i', REMOTE['key'], '-l', REMOTE['user'], '--', REMOTE['host'],
        'powershell.exe -NoProfile -NonInteractive -EncodedCommand ' + program,
    ]
    result = {}
    started = time.time()
    for number,(group,payload) in enumerate(requests,1):
        if number==1 or number%10==0 or number==len(requests):
            print(f'{phase} batch {number}/{len(requests)}, {len(result)}/{count} complete',flush=True)
        for attempt in range(len(RETRY_WAITS)+1):
            telemetry.stage(phase,len(result),count,started,group[0],
                            batch=number,batches=len(requests),attempt=attempt+1)
            try:
                records = query_batch(cmd,payload,group,timeout+10)
            except TimeoutError as error:
                if attempt==len(RETRY_WAITS):
                    # Avoid leaking encoded commands, credentials or stderr.
                    raise RuntimeError(f'{phase} batch {number}/{len(requests)} failed after {attempt+1} attempts: {error}') from None
                delay = RETRY_WAITS[attempt]
                print(f'WARNING: {phase} batch {number}/{len(requests)}: {error}. Retrying in {delay}s',flush=True)
                time.sleep(delay)
            else:
                result.update(records)
                break
    if requests:
        print(f'{phase} complete: {len(result)}/{count} files',flush=True)
        telemetry.update(stage=None,phase=phase+' complete')
    return result


def query_batch(cmd, payload, names, timeout):
    """Require exactly one indexed record per path before accepting a batch."""
    # subprocess.run kills and reaps the local SSH child on expiry. Remote
    # script failures, authentication problems and malformed data fail closed.
    try:
        reply = subprocess.run(cmd,input=payload,capture_output=True,check=True,timeout=timeout)
    except subprocess.TimeoutExpired:
        raise TimeoutError('SSH batch deadline expired') from None
    except subprocess.CalledProcessError as error:
        lines = (error.stdout or b'').splitlines()
        match = re.fullmatch(rb'MISSING ([0-9]+)', lines[-1]) if lines else None
        if error.returncode == 42 and match and int(match[1]) < len(names):
            raise SourceChanged(f'Source disappeared: {names[int(match[1])]!r}') from None
        if error.returncode==124:
            raise TimeoutError('Windows worker deadline expired') from None
        if error.returncode==255 and re.search(
                rb'connection (?:reset|closed|refused|timed out)|broken pipe|network is unreachable|no route to host',
                error.stderr or b'',re.I):
            raise TimeoutError('SSH transport interrupted') from None
        raise RuntimeError(f'Windows file query failed (SSH exit {error.returncode}). Check connectivity and file access.') from None
    lines = reply.stdout.decode('ascii').splitlines()
    result = {}
    for i, (name, line) in enumerate(zip(names, lines, strict=True)):
        match = re.fullmatch(str(i) + r' ([0-9A-F]{64})', line)
        if not match:
            raise ValueError('Invalid Windows file query response')
        result[name] = match[1].lower()
    return result


# --- 2. Translate inventory names without following links outside current ---
# A listing may be stale. Recheck paths before moving and refuse a file
# that changed while its contents were being read.
def checked(base, name):
    """Reject paths that could escape the mirror or traverse a symlink."""
    path = base / name
    if (not name or name.startswith('/') or any(x in ('', '.', '..') for x in name.split('/'))
            or path.resolve() != path or not path.is_relative_to(base) or path.is_symlink()):
        raise ValueError(f'Unsafe move path: {name!r}')
    return path


def stamp(path):
    """Capture a local identity that changes on replacement or metadata edits."""
    s = path.lstat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def digest(path, report=None):
    """Hash a file and optionally report each block read by an audit."""
    with path.open('rb') as stream:
        if report is None:
            return hashlib.file_digest(stream, 'sha256').hexdigest()
        # Audits report progress inside long files even without Pi sensors.
        result = hashlib.sha256()
        while block := stream.read(256 * 1024):
            result.update(block)
            report(len(block))
        return result.hexdigest()


def batch_digest():
    """Share the Pi thermal controller across a pass through local files."""
    # Share one thermal budget across a pass through the mirror. PowerShell
    # computes Windows hashes separately and does not consume Pi CPU time.
    if PI:
        from adaptive import Verification
        return Verification().digest
    return digest


# --- 3. Plan without changing the filesystem ---
# Inventory differences narrow the search to old-only and new-only paths.
# Size is a cheap filter, never proof of equality. Duplicate content uses a
# queue so a single old file can satisfy at most one new name. A directory
# move becomes a set of file moves, even when a few children were edited.
def plan(source, current, incoming, existing):
    """Match equal-size candidates by content without changing the mirror."""
    if REMOTE.get('track_moves', True) is False and source.startswith('desk:/'):
        return []
    old = existing.keys() - incoming.keys()
    new = incoming.keys() - existing.keys()
    sizes = {existing[n][0] for n in old} & {incoming[n][0] for n in new}
    if not sizes:
        return []
    names = sorted(n for n in new if incoming[n][0] in sizes)
    for name in names:
        checked(current, name)
    print(f'Checking {len(names)} possible new paths by SHA-256', flush=True)
    if source.startswith('desk:/'):
        hashes = windows_hashes(source, names)
    else:
        hashes = {n: digest(checked(Path(source), n)) for n in names}

    targets = defaultdict(deque)
    for n in names:
        targets[incoming[n][0], hashes[n]].append(n)
    moves = []
    local_digest = batch_digest()
    for name in sorted(old):
        size = existing[name][0]
        if size not in sizes:
            continue
        path = checked(current, name)
        before = stamp(path)
        candidates = targets.get((size, local_digest(path)))
        if before != stamp(path) or before[2] != size:
            raise RuntimeError('Mirror changed while hashing')
        if candidates:
            target = candidates.popleft()
            moves.append((name, target, before, incoming[target][1]))
    return moves


# --- 4. Commit only after the caller approves the remaining deletions ---
# Linux renameat2 with RENAME_NOREPLACE (1) preserves the inode and never
# overwrites an unexpected target. Each move is atomic. If a later step fails,
# the next inventory sees completed moves at their new names. Match the source
# timestamp so SFTP's normal size/time comparison skips the moved content.
def apply(current, moves):
    """Apply approved renames only while the planned file identities still match."""
    if not moves:
        return
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    total = 0
    for old, new, before, modified in moves:
        src, dst = checked(current, old), checked(current, new)
        if stamp(src) != before:
            raise RuntimeError('Mirror changed before rename')
        timestamp = datetime.fromisoformat(modified).timestamp()
        dst.parent.mkdir(parents=True, exist_ok=True)
        if rename(-100, os.fsencode(src), -100, os.fsencode(dst), 1):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), str(dst))
        os.utime(dst, (dst.stat().st_atime, timestamp), follow_symlinks=False)
        total += before[2]
    print(f'Local moves: {len(moves)} files, {total} bytes reused', flush=True)
