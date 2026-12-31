"""Resume full baseline comparisons using completed rclone matches only."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from threading import Thread
import time

import moves
from reconcile import file_list
import telemetry
from settings import REMOTE


# Windows SFTP timestamps can be rounded to seconds. On PowerShell-capable
# accounts also read the filesystem change time, which normally advances
# even when a program restores the last-write time. Exclude last access,
# since verification itself reads every file. No file data is transferred.
CHANGE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    Add-Type -TypeDefinition @'
using System;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
public static class FileSnapshot {
    [StructLayout(LayoutKind.Sequential)]
    struct Basic {
        public long Created, Accessed, Written, Changed;
        public uint Attributes;
    }
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool GetFileInformationByHandleEx(
        SafeFileHandle handle, int kind, out Basic data, int size);
    public static string Read(string path) {
        using (var f = File.Open(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete)) {
            Basic b;
            if (!GetFileInformationByHandleEx(f.SafeFileHandle, 0, out b, Marshal.SizeOf(typeof(Basic))))
                throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            return String.Format("{0:X16}{1:X16}{2:X16}{3:X16}", b.Created, b.Written, b.Changed, f.Length);
        }
    }
}
'@
    $bytes = [Convert]::FromBase64String([Console]::In.ReadLine())
    $paths = ConvertFrom-Json -InputObject ([Text.Encoding]::UTF8.GetString($bytes))
    $i = 0
    foreach ($p in $paths) {
        try {
            $stamp = [FileSnapshot]::Read($p)
        } catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] {
            [Console]::WriteLine(('MISSING {0}' -f $i))
            exit 42
        }
        [Console]::WriteLine(('{0} {1}' -f $i,$stamp))
        $i++
    }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
"""


def fingerprints(pair, source, current, incoming, existing):
    """Bind each reusable match to both current file identities and the pair."""
    # A saved line identifies one particular comparison, not just a name
    # or a position in a listing. A rename, replacement, or different pair
    # must never inherit that file's credit. Linux ctime catches edits even
    # when an application restores mtime. SFTP exposes only size and mtime.
    def local(base, name):
        """Reject links and special files before trusting filesystem metadata."""
        path = moves.checked(base, name)
        if not stat.S_ISREG(path.lstat().st_mode):
            raise RuntimeError(f'Expected regular file: {name!r}')
        return moves.stamp(path)

    windows = source.startswith('desk:/')
    # Validate every path before handing any input to Windows.
    mirror = {}
    started = time.time()
    for index,name in enumerate(incoming):
        if index%250==0:
            telemetry.stage('Mirror metadata',index,len(incoming),started,name)
        if '\n' in name or '\r' in name or (windows and ('\\' in name or ':' in name)):
            raise RuntimeError('Unsafe verification filename')
        mirror[name] = local(current,name)
    stamps = {}
    if windows and REMOTE.get('track_moves',True):
        stamps = moves.windows_query(source,sorted(incoming),CHANGE_SCRIPT)
    prefix = ['download-v1', pair, str(current)]
    result = {}
    for name in incoming:
        remote = stamps.get(name) if windows else local(Path(source), name)
        record = [prefix, name, incoming[name], remote, existing[name], mirror[name]]
        result[name] = hashlib.sha256(json.dumps(record).encode()).hexdigest()
    telemetry.update(stage=None)
    return result


def load(path):
    """Read complete receipts only from a private, single-link regular file."""
    # Only read our own private regular file. A torn last line cannot
    # match a complete fingerprint. Never follow a redirected checkpoint.
    if path.is_symlink():
        raise RuntimeError('Unsafe verification checkpoint')
    if not path.exists():
        return set()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise RuntimeError('Unsafe verification checkpoint')
        return {line[:-1].decode('ascii',errors='replace') for line in stream
                if len(line)==65 and line.endswith(b'\n')}


@contextmanager
def matches(path, keys, reused):
    """Provide rclone a pipe and require one full match per outstanding file."""
    # Compact the old checkpoint atomically, discarding all stale entries.
    # The open descriptor continues to refer to this exact inode after the
    # rename. Only the worker writes it. rclone sends names through a pipe.
    with NamedTemporaryFile(dir=path.parent, delete=False, buffering=0) as saved:
        try:
            for name in reused:
                if saved.write((keys[name]+'\n').encode()) != 65:
                    raise OSError('Short verification checkpoint write')
            os.fsync(saved.fileno())
            os.replace(saved.name,path)
        finally:
            Path(saved.name).unlink(missing_ok=True)

        remaining = keys.keys() - reused
        errors = []
        reader,writer = os.pipe()

        def receive():
            """Drain matches concurrently so stdout cannot block the comparer."""
            # --match emits a line only after comparing a complete file.
            # Flush to the kernel immediately and periodically sync to disk.
            # A sudden power loss may repeat recent work. Never infer success
            # from the last active file or a sampled percentage.
            try:
                with os.fdopen(reader,'rb') as stream:
                    deadline = time.monotonic()+10
                    for raw in stream:
                        name = raw[:-1].decode('utf-8')
                        if not raw.endswith(b'\n') or name not in remaining:
                            raise RuntimeError('Unexpected verification match report')
                        remaining.remove(name)
                        if saved.write((keys[name]+'\n').encode()) != 65:
                            raise OSError('Short verification checkpoint write')
                        if time.monotonic() >= deadline:
                            os.fsync(saved.fileno())
                            deadline = time.monotonic()+10
            except Exception as error:
                errors.append(error)

        worker = Thread(target=receive,daemon=True)
        worker.start()
        try:
            with os.fdopen(writer,'wb') as output:
                yield output
        finally:
            worker.join()
            os.fsync(saved.fileno())
        if errors:
            raise errors[0]
        if remaining:
            raise RuntimeError(f'Incomplete verification report: {len(remaining)} files missing')


def compare(rc, listing, pair, source, current, incoming, existing):
    """Verify outstanding files, then revalidate both complete inventories."""
    # A filtered check cannot detect destination-only files. Require full
    # inventories before selecting the outstanding paths and again before
    # the caller publishes .verified. Never authorize an empty source.
    path = current.parent/'.verify-progress'
    if not incoming or incoming.keys()!=existing.keys() or any(
            incoming[n][0]!=existing[n][0] for n in incoming):
        # Retain rclone's per-file diagnostics for missing or resized files.
        rc('check',source,current,'--size-only')
        raise RuntimeError('Verification inventories differ')

    keys = fingerprints(pair,source,current,incoming,existing)
    saved = load(path)
    reused = {n for n,key in keys.items() if key in saved}
    # Even if stopped after the last match, require a new clean child exit
    # and final sensor check. Prefer the smallest file for this last check.
    if len(reused)==len(keys):
        reused.remove(min(reused,key=lambda n:incoming[n][0]))
    credit = sum(incoming[n][0] for n in reused)
    print(f'Verification checkpoint: reusing {len(reused)}/{len(keys)} files, '
          f'{credit} bytes. Checking {len(keys)-len(reused)} files.',flush=True)
    telemetry.update(common=len(incoming), checks=0, resumed_files=len(reused),
                     resumed_bytes=credit, comparison_total=sum(v[0] for v in incoming.values()),
                     comparison_started=time.time())
    args = ('check',source,current,'--download','--match','-')
    with matches(path,keys,reused) as output:
        if reused:
            with file_list(keys.keys()-reused) as paths:
                rc(*args,'--files-from-raw',paths,stdout=output)
        else:
            rc(*args,stdout=output)

    telemetry.update(phase='Rechecking inventories',active=[])
    telemetry.stage('Final inventories')
    if (listing(source)!=incoming or listing(current)!=existing or
            fingerprints(pair,source,current,incoming,existing)!=keys):
        raise moves.SourceChanged('Verification inventory changed during comparison')
    telemetry.update(stage=None,phase='Final checks complete')
    path.unlink()
