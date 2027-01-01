"""Open only explicitly enrolled local catalogs. No imports from live settings."""
from contextlib import contextmanager, closing
from dataclasses import asdict, dataclass
from functools import lru_cache
import os
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from .schema import APP_ID, DDL, FORMAT


class CatalogError(Exception):
    """An identity or consistency check failed. Stop and preserve evidence."""


def require(ok, reason):
    """Keep safety checks active even under python -O."""
    if not ok:
        raise CatalogError(reason)


def uid():
    """Generate once on the coordinating host and reuse on both disks."""
    return uuid4().hex


def now():
    """UTC epoch seconds for events. File timestamps are stored in nanoseconds."""
    return int(time.time())


@dataclass(frozen=True)
class Binding:
    """Immutable enrollment supplied by the caller after mount validation."""
    pair_id: str
    pair_name: str
    role: str
    source_host: str
    source_user: str
    source_root: str
    storage_name: str
    storage_uuid: str
    pair_root: str

    def directory(self):
        """Never redirect state through a symlink or create a missing mount."""
        require(all(isinstance(v,str) and v.strip() for v in asdict(self).values()),
                'Incomplete enrollment')
        root = Path(self.pair_root)
        require(root.is_absolute() and root.resolve()==root and root.is_dir()
                and root.parent!=root, 'Invalid pair directory')
        return root/'.backup'


@contextmanager
def transaction(db):
    """Keep each local change atomic, including failures during commit."""
    require(not db.in_transaction, 'Nested catalog transaction')
    db.execute('BEGIN IMMEDIATE')
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise


def reserve(path):
    """Refuse replacement, even for a dangling symlink."""
    os.close(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600))


def _connect(path, readonly=False):
    """Use mode=rw or ro so opening never silently initializes a missing DB."""
    require(path.is_file() and path.resolve()==path and path.stat().st_nlink==1
            and not path.stat().st_mode & 0o077, 'Missing or unsafe catalog')
    db = sqlite3.connect(path.as_uri()+('?mode=ro' if readonly else '?mode=rw'),
                         uri=True, timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA recursive_triggers=ON')
    db.execute('PRAGMA synchronous=FULL')
    db.execute('PRAGMA trusted_schema=OFF')
    return db


def _definitions(db):
    """Include indexes and safety triggers that page integrity checks cannot validate."""
    return {tuple(row) for row in db.execute(
        "SELECT type,name,sql FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'")}


@lru_cache(maxsize=1)
def _expected():
    """Build the format signature with the same SQLite runtime as the reader."""
    with closing(sqlite3.connect(':memory:')) as reference:
        reference.executescript(DDL)
        return _definitions(reference)


def check(db):
    """Check the application, schema version, SQLite pages and relationships."""
    require(db.execute('PRAGMA application_id').fetchone()[0]==APP_ID and
            db.execute('PRAGMA user_version').fetchone()[0]==FORMAT,
            'Unknown catalog or unsupported format')
    require(db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
            and not db.execute('PRAGMA foreign_key_check').fetchone(),
            'Damaged catalog or foreign keys')
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    require(set('catalog generations versions paths observations operations scrub_state incidents'.split())
            <= tables, 'Incomplete catalog schema')
    require(_definitions(db)==_expected(),'Catalog schema differs from expected format')


def create(binding):
    """Explicit enrollment only. Never adopt an existing tree or replace a lost catalog."""
    directory = binding.directory()
    require(not any(directory.parent.iterdir()), 'Enrollment requires an empty pair directory')
    directory.mkdir(mode=0o700)
    path = directory/'integrity.sqlite3'
    reserve(path)
    with closing(_connect(path)) as db:
        db.execute('PRAGMA journal_mode=DELETE')
        # executescript starts with an implicit commit. Put BEGIN inside the
        # script so DDL and the one binding row become durable together.
        db.executescript('BEGIN IMMEDIATE;'+DDL)
        db.execute(f'PRAGMA application_id={APP_ID}')
        db.execute(f'PRAGMA user_version={FORMAT}')
        db.execute('INSERT INTO catalog VALUES(1,?,?,?,?,?,?,?,?,?,?,NULL,?)',
                   (uid(),*asdict(binding).values(),now()))
        check(db)
        db.commit()
    return path


@contextmanager
def connect(binding, readonly=False, discover=False):
    """Reject a swapped or misconfigured device before exposing any write API."""
    directory = binding.directory()
    require(directory.is_dir() and not directory.is_symlink()
            and not directory.stat().st_mode & 0o077, 'Missing or unsafe private directory')
    with closing(_connect(directory/'integrity.sqlite3',readonly)) as db:
        check(db)
        row = db.execute('SELECT * FROM catalog').fetchone()
        require(not discover or readonly,'Discovery requires read-only mode')
        require(row and row['pair_id'] and all(row[k]==v for k,v in asdict(binding).items()
                if not (discover and k=='pair_id')),'Binding mismatch')
        require(db.execute('PRAGMA journal_mode').fetchone()[0]=='delete','Unexpected journal mode')
        yield db
