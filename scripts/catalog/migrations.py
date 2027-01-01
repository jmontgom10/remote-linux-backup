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
    executescript or commit. The standalone format 1 upgrade is explicit.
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


def upgrade_one(db, destination):
    """Rebuild only the version constraint, preserving IDs, triggers and rows.

    Use an idle, locked format 1 connection. No live job invokes this.
    Foreign keys must be off outside the transaction for SQLite's table
    rebuild. The migration checks all references before committing.
    """
    import sqlite3
    from .schema import DDL

    def rebuild(connection):
        """Reuse the exact new table, index and trigger definitions."""
        with closing(sqlite3.connect(':memory:')) as fresh:
            fresh.executescript(DDL)
            definitions = fresh.execute("""SELECT sql FROM sqlite_schema
                WHERE tbl_name='versions' AND sql IS NOT NULL ORDER BY rowid""").fetchall()
        connection.execute('CREATE TEMP TABLE saved_versions AS SELECT * FROM versions')
        connection.execute('DROP TABLE versions')
        connection.execute(definitions[0][0])
        connection.execute('INSERT INTO versions SELECT * FROM saved_versions')
        connection.execute('DROP TABLE saved_versions')
        for sql, in definitions[1:]:
            connection.execute(sql)

    require(not db.in_transaction,'Upgrade requires idle connection')
    db.execute('PRAGMA foreign_keys=OFF')
    try:
        upgrade(db,destination,{1:rebuild},2)
    finally:
        db.execute('PRAGMA foreign_keys=ON')
