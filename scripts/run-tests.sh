#!/bin/bash
# Run from any directory on Linux. Copy only tracked program inputs to an
# isolated tree. No private configuration, SSH keys or NAS paths are needed.
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 - "$@" <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import shutil
import subprocess
import sys

with TemporaryDirectory(prefix='mirror-tests-') as tmp:
    tree = Path(tmp)
    for folder in ('scripts', 'systemd'):
        shutil.copytree(folder, tree / folder, ignore=shutil.ignore_patterns('__pycache__'))
    template = Path('backup.example.toml').read_text()
    (tree / 'backup.example.toml').write_text(template)
    # Exercise the shipped v2 sample without exposing private host settings.
    (tree / 'doc/v2').mkdir(parents=True)
    shutil.copy('doc/v2/backup.example.toml',tree/'doc/v2')
    config = template.replace('/srv/backup', str(tree / 'disk'))
    (tree / 'backup.toml').write_text(config)
    (tree / 'disk/mirrors').mkdir(parents=True)
    # Discard user-supplied Python, rclone and SSH environment overrides.
    env = dict(PATH='/usr/bin:/bin', HOME=tmp, TMPDIR=tmp, LC_ALL='C.UTF-8',
               PYTHONPATH=str(tree / 'scripts'), PYTHONDONTWRITEBYTECODE='1')
    result = subprocess.run([sys.executable, '-m', 'unittest', 'discover',
                             '-s', 'scripts/tests', '-v', *sys.argv[1:]],
                            cwd=tree, env=env)
    sys.exit(result.returncode)
PY
