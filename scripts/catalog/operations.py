"""Durable local intent and compare-and-set progress for a single device."""
import json

from .connection import now, require
from .records import relative


def intent(db, generation, operation, kind, identity, source=None, target=None,
           staging=None, old=None, new=None, expected=None):
    """Journal before touching files. Repeating an ID must describe identical work."""
    for path in (source,target,staging):
        if path is not None:
            relative(path)
    values = (operation,generation,kind,old,new,source,target,staging,
              json.dumps(identity,sort_keys=True,allow_nan=False),expected)
    existing = db.execute("""SELECT operation_id,generation_id,kind,old_version_id,
                             new_version_id,source_path,target_path,staging_path,
                             source_identity,expected_digest FROM operations WHERE operation_id=?""",
                          (operation,)).fetchone()
    if existing:
        require(tuple(existing)==values,'Conflicting replay')
        return
    require(db.execute("SELECT 1 FROM generations WHERE generation_id=? AND state='pending'",
                       (generation,)).fetchone(),'No pending generation')
    db.execute("""INSERT INTO operations VALUES(?,?,?,?,?,?,?,?,'pending',?,?,0,NULL,?,?)""",
               (*values,now(),now()))


def advance(db, operation, phase, error=None):
    """Retain the last proven boundary on failure. Retry decisions belong to the guard."""
    row = db.execute('SELECT phase,kind FROM operations WHERE operation_id=?',(operation,)).fetchone()
    require(row,'Missing operation')
    current,kind = row
    if error:
        require(current!='complete' and phase==current,'Invalid failure boundary')
        db.execute("""UPDATE operations SET last_error=?,attempt_count=attempt_count+1,
                      updated_at=? WHERE operation_id=?""",(error,now(),operation))
        return
    stages = ['pending','copying','verified','published','complete']
    if kind in ('move','archive','expire'):
        stages.remove('copying')
    if kind=='verify':
        stages = ['pending','verified','complete']
    require(phase in stages and stages.index(phase)-stages.index(current) in (0,1),
            'Unproven operation transition')
    db.execute('UPDATE operations SET phase=?,last_error=NULL,updated_at=? WHERE operation_id=?',
               (phase,now(),operation))


def unfinished(db):
    """Return work to reconcile against the actual filesystem before retry."""
    return db.execute("SELECT * FROM operations WHERE phase!='complete' ORDER BY rowid")
