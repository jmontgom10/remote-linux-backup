"""Checked point-in-time copies of an idle catalog."""
from contextlib import closing
from pathlib import Path

from .connection import _connect, check, require, reserve



def snapshot(db, destination):
    """Use SQLite's consistent backup API. Never overwrite a recovery point."""
    require(not db.in_transaction, 'Snapshot requires an idle connection')
    path = Path(destination).absolute()
    reserve(path)
    with closing(_connect(path)) as target:
        db.backup(target)
        check(target)
    return path
