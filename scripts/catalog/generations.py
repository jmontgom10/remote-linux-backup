"""Local publication, manifest comparison and recoverable peer acknowledgements."""
from contextlib import contextmanager
from hashlib import sha256
import json

from .connection import now, require, transaction


def head(db):
    """Return the committed local generation, if one exists."""
    return db.execute("""SELECT g.* FROM generations g JOIN catalog c
                         ON c.committed_generation=g.generation_id""").fetchone()


def verified(db):
    """An old success cannot hide a newer failure or a change of placement."""
    require(not db.execute("""SELECT 1 FROM paths p JOIN versions v USING(version_id)
                WHERE
                (SELECT outcome FROM observations o WHERE o.path_id=p.path_id
                 AND o.mapping_generation=p.generation_id ORDER BY o.rowid DESC LIMIT 1)
                 IS NOT 'match' LIMIT 1""").fetchone(),'Missing local evidence')


def clear(db):
    """Reject work while a failed generation or incident awaits disposition."""
    require(not db.execute("SELECT 1 FROM generations WHERE state IN ('pending','failed')").fetchone()
            and not db.execute("SELECT 1 FROM operations WHERE phase!='complete'").fetchone()
            and not db.execute('SELECT 1 FROM incidents WHERE resolved_at IS NULL').fetchone(),
            'Unfinished work or unresolved incident')
    verified(db)


def manifest(db):
    """Stream the logical content in stable order, excluding device-specific evidence."""
    digest = sha256()
    rows = db.execute("""SELECT p.*,v.generation_id, size_bytes,hex(sha256),v.source_created_ns,
                         v.source_modified_ns,v.source_changed_ns,provenance,accepted_at
                         FROM paths p JOIN versions v USING(version_id) ORDER BY p.path_id""")
    for row in rows:
        digest.update(json.dumps(tuple(row),separators=(',',':')).encode()+b'\n')
    return digest.digest()


def begin(db, generation, kind, config, inventory, replicated, prepare=None):
    """Commit intent separately so a crash cannot erase the pending generation."""
    with transaction(db):
        clear(db)
        previous = head(db)
        role = db.execute('SELECT role FROM catalog').fetchone()[0]
        require(replicated or role=='primary','Replica cannot run alone')
        if previous:
            require(previous['primary_ack'] and
                    (not previous['replica_required'] or previous['redundant_ack'])
                    and previous['replica_required']==replicated
                    and previous['manifest_digest']==manifest(db),'Unconfirmed previous generation')
        db.execute("""INSERT INTO generations(generation_id,parent_id,kind,state,
                      config_digest,inventory_digest,replica_required,started_at)
                      VALUES(?,?,?,'pending',?,?,?,?)""",
                   (generation,previous['generation_id'] if previous else None,kind,
                    config,inventory,replicated,now()))
        # Persist the entire execution plan with its generation or neither.
        # All source and device IO must finish before entering this callback.
        if prepare is not None:
            prepare()


@contextmanager
def publish(db, generation):
    """Apply logical records and the local acknowledgement in one transaction.

    Workers must already have reconciled the actual files. No file IO belongs
    inside this block. Rollback retains the previous manifest and durable intent.
    """
    with transaction(db):
        require(db.execute("SELECT 1 FROM generations WHERE generation_id=? AND state='pending'",
                           (generation,)).fetchone(),'No pending generation')
        yield db
        require(not db.execute("SELECT 1 FROM operations WHERE phase!='complete'").fetchone()
                and not db.execute('SELECT 1 FROM incidents WHERE resolved_at IS NULL').fetchone(),
                'Unfinished operation or incident')
        # A newly published mapping must have a completed local comparison.
        verified(db)
        require(not db.execute("""SELECT 1 FROM versions v WHERE generation_id=?
                    AND NOT EXISTS (SELECT 1 FROM paths p WHERE p.version_id=v.version_id)""",
                    (generation,)).fetchone(),'Unmapped accepted version')
        require(not db.execute("""SELECT 1 FROM operations o WHERE generation_id=?
                    AND new_version_id IS NOT NULL AND NOT EXISTS
                    (SELECT 1 FROM versions v WHERE v.version_id=o.new_version_id
                     AND (o.expected_digest IS NULL OR v.sha256=o.expected_digest))""",
                    (generation,)).fetchone(),'Unresolved candidate version')
        primary = db.execute('SELECT role FROM catalog').fetchone()[0]=='primary'
        db.execute("""UPDATE generations SET state='committed',manifest_digest=?,
                      primary_ack=?,redundant_ack=?,committed_at=? WHERE generation_id=?""",
                   (manifest(db),primary,not primary,now(),generation))
        db.execute('UPDATE catalog SET committed_generation=?',(generation,))


def compare(primary, replica):
    """Require independent local commits with matching lineage and actual records."""
    for db in (primary,replica):
        clear(db)
    a,b = [db.execute('SELECT * FROM catalog').fetchone() for db in (primary,replica)]
    require(a['role']=='primary' and b['role']=='redundant' and a['catalog_id']!=b['catalog_id']
            and a['storage_uuid'].lower()!=b['storage_uuid'].lower()
            and all(a[k]==b[k] for k in ('pair_id','pair_name','source_host','source_user','source_root')),
            'Incompatible peers')
    left,right = head(primary),head(replica)
    require(left and right and left['primary_ack'] and right['redundant_ack']
            and left['replica_required'] and right['replica_required'],'Missing local acknowledgement')
    keys = ('generation_id','parent_id','kind','config_digest','inventory_digest','manifest_digest')
    require(all(left[k]==right[k] for k in keys)
            and manifest(primary)==manifest(replica)==left['manifest_digest'],
            'Stale or divergent catalogs')
    return bool(left['redundant_ack'] and right['primary_ack'])


def acknowledge(primary, replica):
    """Run under the global writer lock. Either commit can be replayed after a crash."""
    if compare(primary,replica):
        return
    for db in (primary,replica):
        with transaction(db):
            db.execute("""UPDATE generations SET primary_ack=1,redundant_ack=1
                          WHERE generation_id=(SELECT committed_generation FROM catalog)""")
    require(compare(primary,replica),'Incomplete acknowledgement')
