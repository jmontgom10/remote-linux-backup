# Phase 4 · Independent source verification

[Configuration](configuration.md) · [Catalog](database.md) · [Roadmap](README.md)

The standalone Python package in `scripts/integrity` obtains SHA-256 on
Windows or from an independent SFTP read. It compares that evidence with a
fresh local read of a staged file. Phase 5 will integrate it with production
transfers and journal replay. No package import starts a job, clears a hold,
changes the active TOML or automatically enrolls a database.

## Choose the source method

| Method | Source digest | Requirements |
| --- | --- | --- |
| windows | Windows CPU, direct .NET Framework executable | SSH command execution, installed helper, readable files |
| powershell | Windows CPU, same C# logic loaded through Add-Type | Windows PowerShell and permission to compile the worker |
| sftp | Linux CPU, second streamed source read | SFTP, track_moves=false, one worker |

Windows hashing avoids a second network download. The source disk still
reads the bytes for hashing and transfer. An SSH account restricted to SFTP
cannot launch either Windows worker. There is no implicit fallback. Resolve
authorization, host-key or installation errors before retrying.

### Direct Windows worker

On a Windows desktop with the 64-bit .NET Framework 4 compiler and
System.Web.Extensions, open Command Prompt in the Windows checkout.

```bat
scripts\integrity\workers\build.cmd
```

The batch file compiles `BackupHash.cs` into a local, Git-ignored
`BackupHash.exe`. No package manager or persistent Windows service is
required. Rebuild after changing the C# source. For deployment use a trusted
location that the SSH account can read and execute but cannot replace.
The example below assumes an operator has placed the binary there. Use an
SSH shell that permits direct execution. Paths must use a drive letter,
backslashes, and simple directory names containing ASCII letters, digits,
underscores or hyphens. This restriction applies to the executable path.
Source filenames are passed separately as data.

In a private **review copy** of the schema 2 configuration, edit the existing
table once. Leave the production installation unchanged during Phase 4.

```toml
[integrity]
mode = 'incremental'
algorithm = 'sha256'
source_hash_method = 'windows'
windows_helper = 'C:\BackupTools\BackupHash.exe'
hash_workers = 1
source_change_retries = 1
source_change_delay_seconds = 30
```

Validate with `python3 scripts/config.py "$HOME/backup-v2-review.toml"`.
Validation checks the path syntax only. The legacy transfer engine rejects
custom worker settings it cannot honor. For PowerShell omit windows_helper
and select powershell. For SFTP omit it, select sftp and disable track_moves.
Omitting the method keeps the legacy choice based on track_moves. No
changes are required on an existing installation.

## Integration checks

With SSH access configured, from the Linux checkout the following optional
diagnostic reads **only** the test photos folder and prints one digest. It
expects a schema 2 review file with a photos pair, Windows command access,
the chosen launcher and valid local credential paths. It performs no job
activation or catalog writes. Select the method in the review file.

```bash
PYTHONPATH=scripts python3 -B - <<'PY'
from pathlib import Path
import tomllib
from storage_plan import parse
from integrity import Windows, Stamp, Reference
plan = parse(tomllib.loads((Path.home()/'backup-v2-review.toml').read_text()))
root = 'D:/test-backup-data/photos'
assert any(p['source'].replace(chr(92), '/') == root for p in plan.data['pair'])
worker = Windows(plan.data['remote'], root, plan.data['integrity'])
name = 'example.jpg'  # replace with one existing test filename
stamp = worker.query({name:0})[name]
assert isinstance(stamp, Stamp)
ref = worker.query({name:stamp.size}, hashing=True)[name]
assert isinstance(ref, Reference) and ref.stamp == stamp
print(ref.provenance, stamp.size, ref.digest.hex())
PY
```

Compare the output with an independently computed SHA-256 for that test
file. Benchmark 1, 2 and 4 workers on representative files before increasing
the default of one. Additional readers can compete with active transfers.

## Boundaries and safety

* One Windows process per batch uses 1–4 concurrent readers. Requests contain
  up to 250 metadata paths or 100 hash paths and at most 64 KiB of encoded
  JSON including the newline. Hash batches target 256 MiB. Larger individual
  files run alone. The PowerShell adapter sends trusted code separately.
* Metadata and hashing deadlines are 90 and 3,600 seconds respectively.
  The Linux caller allows ten more seconds. Closing stdin signals cancellation.
  Retry recognized transport interruptions and deadlines twice after 2 and
  5 seconds. Reject malformed, missing and duplicate replies. Indexed progress
  events report cumulative bytes for a file. They never grant hash credit.
* The worker permits writers while reading, checks creation, write and change
  times, size, volume and file ID around hashing, and reopens the name to
  detect replacement. Reparse points are rejected. Windows filesystem and
  framework path limits still apply. SFTP can compare only size and mtime.
  These checks cannot provide a point-in-time snapshot across multiple files.
* `integrity.source(plan, pair, run)` chooses the explicit provider. Supply a
  guarded rclone runner for SFTP. Call `verify(provider, sizes, stage, policy,
  pi=True)` for a bounded group under the existing supervisor. The stage
  callback must provide unique, private, absolute paths to flushed and closed
  downloads. Preserve previous versions and suspect files. The Pi uses one
  adaptive controller across the group's reads with the existing 75°C cutoff.
* Metadata checks bracket the transfer and local verification. Process stable
  files first and retry only unstable names. A changed size requires a fresh
  plan. Exhausted retries return deferred reasons. Never authorize removal
  from a partial inventory or claim completion with deferred files.
  A stable mismatch raises Mismatch and blocks publication.
* Call `revalidate` just before publication. Use `Evidence.accept` in the
  catalog transaction, then record the final placement and freshly measured
  local identity. Format 3 distinguishes SOURCE_WINDOWS from SOURCE_POWERSHELL
  and SOURCE_SFTP. The caller owns guard enforcement, incident journaling,
  archival, replication, and any filesystem changes.

Run `./scripts/run-tests.sh` for isolated tests, including malformed batches,
deadlines, changed files, a real local rclone read and catalog publication.
No test in that suite requires a live Windows account.
