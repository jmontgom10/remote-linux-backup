"""Explicit upgrade primitives. Never migrate as a side effect of opening."""
from contextlib import closing
from pathlib import Path

from .connection import _connect, check, require, reserve, transaction
from .schema import FORMAT


def snapshot(db, destination):
    """Use SQLite's consistent backup API. Never overwrite a recovery point."""
    require(not db.in_transaction, 'Snapshot requires an idle connection')
    path = Path(destination).absolute()
    reserve(path)
    with closing(_connect(path)) as target:
        db.backup(target)
        check(target,db.execute('PRAGMA user_version').fetchone()[0])
    return path


def upgrade(db, destination, steps, target=FORMAT):
    """Run reviewed sequential migration functions under one exclusive writer.

    The caller holds the application lock. Each function uses execute, never
    executescript or commit. Format 1 has no predecessor in production.
    """
    version = db.execute('PRAGMA user_version').fetchone()[0]
    require(0<version<target and all(i in steps for i in range(version,target)),
            'Unsupported migration path')
    check(db,version)
    snapshot(db,destination)
    with transaction(db):
        for old in range(version,target):
            steps[old](db)
            db.execute(f'PRAGMA user_version={old+1}')
            check(db,old+1)
