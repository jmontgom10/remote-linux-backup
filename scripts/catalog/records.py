"""File identity, logical placement and independent local evidence."""
from pathlib import PurePosixPath
import unicodedata

from .connection import now, require, uid


def relative(path):
    """Keep restore names relative to current or a specific history generation."""
    require(isinstance(path,str) and path and path!='.' and path==str(PurePosixPath(path))
            and '..' not in PurePosixPath(path).parts and not path.startswith('/')
            and not any(c in path for c in ('\\',':','\0')), 'Unsafe relative path')
    return unicodedata.normalize('NFC',path).casefold()


def accept(db, generation, version, size, digest, provenance, accepted_at,
           created_ns=None, modified_ns=None, changed_ns=None):
    """Persist source evidence once. Duplicate content can have different IDs."""
    db.execute('INSERT INTO versions VALUES(?,?,?,?,?,?,?,?,?)',
               (version,generation,size,digest,created_ns,modified_ns,changed_ns,
                provenance,accepted_at))


def place(db, generation, path_id, version, path):
    """Publish a new current mapping. Archive any displaced path first."""
    db.execute("INSERT INTO paths(path_id,version_id,relative_path,path_key,location,generation_id,archive_generation,archived_at,expires_at) VALUES(?,?,?,?,'current',?,NULL,NULL,NULL)",
               (path_id,version,path,relative(path),generation))


def move(db, generation, path_id, path):
    """Update only the name after a verified move. Preserve the content ID."""
    result = db.execute("""UPDATE paths SET relative_path=?,path_key=?,generation_id=?,
                           source_identity=NULL,source_created_ns=NULL,source_modified_ns=NULL,source_changed_ns=NULL
                           WHERE path_id=? AND location='current'""",
                        (path,relative(path),generation,path_id))
    require(result.rowcount==1,'Missing current path')


def remember(db, generation, path_id, stamp):
    """Refresh mutable source evidence without rewriting accepted version history.

    Call after placing or moving a file. A new generation must also supply
    fresh local evidence before publication. Unknown snapshots force a recheck.
    """
    result = db.execute("""UPDATE paths SET generation_id=?,source_created_ns=?,
                        source_modified_ns=?,source_changed_ns=?,source_identity=?
                        WHERE path_id=? AND location='current' AND version_id IN
                        (SELECT version_id FROM versions WHERE size_bytes=?)""",
                        (generation,stamp.created,stamp.modified,stamp.changed,stamp.identity,
                         path_id,stamp.size))
    require(result.rowcount==1,'Source size or mapping mismatch')


def archive(db, generation, path_id, timestamp, days=30):
    """Use the same UTC archival instant and retention period on both copies."""
    require(type(days) is int and days>0,'Invalid retention')
    result = db.execute("""UPDATE paths SET location='history',generation_id=?,
                           archive_generation=?,archived_at=?,expires_at=?
                           WHERE path_id=? AND location='current'""",
                        (generation,generation,timestamp,timestamp+86400*days,path_id))
    require(result.rowcount==1,'Missing current path')


def observe(db, path_id, kind, digest=None, stamp=None, failure=None, error=None):
    """Compare a completed local read with immutable evidence, retaining failures.

    A stamp contains device number, inode, size, mtime_ns and ctime_ns.
    Capture it after publication and validate it around reads in the worker.
    Failures create an incident in the same transaction as the observation.
    """
    require(db.in_transaction,'Observation requires a transaction')
    row = db.execute('SELECT * FROM paths JOIN versions USING(version_id) WHERE path_id=?',
                     (path_id,)).fetchone()
    require(row,'Unknown path')
    if failure is None:
        require(digest is not None and stamp and len(stamp)==5 and
                all(type(n) is int for n in stamp), 'Incomplete read')
        outcome = 'match' if digest==row['sha256'] else 'mismatch'
        require(outcome!='match' or stamp[2]==row['size_bytes'],'Inconsistent file size')
    else:
        require(failure in ('missing','read_error') and digest is None,'Invalid failure')
        outcome = failure
    oid,when = uid(),now()
    db.execute('INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
               (oid,path_id,row['version_id'],digest,*(stamp or (None,)*5),when,kind,
                outcome,error,row['generation_id']))
    if outcome!='match':
        db.execute("""INSERT INTO incidents VALUES(?,?,?,?,?,'open',NULL,NULL,?,NULL,NULL)""",
                   (uid(),row['version_id'],path_id,oid,outcome,when))
    # Keep latest success and latest attempt. Incident evidence is permanent.
    db.execute("""DELETE FROM observations WHERE path_id=? AND observation_id!=?
                  AND observation_id NOT IN (SELECT observation_id FROM incidents)
                  AND (outcome!='match' OR ?='match')""",(path_id,oid,outcome))
    return outcome


def resolve(db, incident, state, note, quarantine=None, source=None):
    """Record operator disposition. No bytes are repaired by this function."""
    require(state in ('quarantined','reviewed','repaired') and note,'Specify a disposition')
    if quarantine:
        relative(quarantine)
    row = db.execute('SELECT * FROM incidents WHERE incident_id=? AND resolved_at IS NULL',
                     (incident,)).fetchone()
    require(row,'No open incident')
    if state=='quarantined':
        require(quarantine,'Missing quarantine location')
    if state=='repaired':
        latest = db.execute("""SELECT * FROM observations WHERE path_id=?
                               ORDER BY rowid DESC LIMIT 1""",(row['path_id'],)).fetchone()
        require(source and row['quarantine_path'] and latest['outcome']=='match'
                and latest['check_type']=='recovery','Unproven recovery')
    db.execute("""UPDATE incidents SET state=?,resolution=?,resolved_at=?,
                  quarantine_path=coalesce(?,quarantine_path),recovery_source=?
                  WHERE incident_id=?""",
               (state,note,None if state=='quarantined' else now(),quarantine,source,incident))


def coverage(db, scope):
    """Stream oldest successes first. Failed reads never advance coverage."""
    return db.execute("""SELECT p.path_id,relative_path,size_bytes,
                         (SELECT max(checked_at) FROM observations o
                          WHERE o.path_id=p.path_id AND o.outcome='match') AS last_ok
                         FROM paths p JOIN versions USING(version_id)
                         WHERE location=? ORDER BY last_ok,p.path_id""",(scope,))


def checkpoint(db, scope, sweep, cursor, started, files, size, deferred, done=False, error=None):
    """Save absolute counters so replaying a completed batch cannot double count."""
    require(not done or (not deferred and not error),'Incomplete sweep')
    when = now()
    db.execute("""INSERT INTO scrub_state VALUES(?,?,?,?,?,?,?,?,?,?)
                  ON CONFLICT(scope) DO UPDATE SET sweep_id=excluded.sweep_id,
                  cursor=excluded.cursor,started_at=excluded.started_at,
                  last_run_at=excluded.last_run_at,
                  last_completed_at=coalesce(excluded.last_completed_at,last_completed_at),
                  files_checked=excluded.files_checked,bytes_checked=excluded.bytes_checked,
                  bytes_deferred=excluded.bytes_deferred,last_error=excluded.last_error""",
               (scope,sweep,cursor,started,when,when if done else None,files,size,deferred,error))
