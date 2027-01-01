"""Journaled local moves. A cycle uses private slots to free occupied names."""
import json

from catalog import operations, records, transaction
from catalog.connection import require
from integrity.verification import identity
from .publication import remember
from .staging import flush


def relocate(job, rows):
    """Process a single independent rename or one entire swap component.

    Before publishing a cycle, park every original in its own slot. A
    published operation proves the parking pass already finished. No
    origin is inferred from its spelling alone during replay.
    """
    db,store = job.db,job.store
    cycle = len(rows)>1
    group = []
    for row in rows:
        data = json.loads(row['source_identity'])
        job.stable(row['target_path'],data)
        origin = store.path('current/'+row['source_path'])
        dest = store.path('current/'+row['target_path'],True)
        slot = store.path(row['staging_path']+'/candidate',cycle) if cycle else origin
        group.append((row,data,origin,dest,slot))

    if not any(row['phase']=='published' for row in rows):
        for row,data,origin,dest,slot in group:
            if row['phase']=='pending':
                require(not cycle or not slot.exists(),'Occupied cycle staging slot')
                store.check(origin,row['expected_digest'],data['local'][2],data['local'])
                operations.advance(db,row['operation_id'],'verified')
            if cycle and not slot.exists():
                # A death just after the first publication can leave the
                # destination populated with no published SQL marker yet.
                if dest.exists() and identity(dest)[:2]==tuple(data['local'][:2]):
                    continue
                store.shift(origin,slot,tuple(data['local']))
                job.event('parked')

    evidence = []
    for row,data,origin,dest,slot in group:
        old = data['local']
        job.stable(row['target_path'],data)
        if slot.exists():
            require(row['phase']!='published' and not dest.exists(),'Occupied move destination')
            stamp = store.check(slot,row['expected_digest'],old[2])
            require(stamp[:4]==tuple(old[:4]),'Unexpected move candidate')
            store.shift(slot,dest,stamp)
            job.event('after_move')
        local = store.check(dest,row['expected_digest'],old[2])
        require(local[:4]==tuple(old[:4]),'Unproven move target')
        flush(dest.parent)
        flush(slot.parent)
        operations.advance(db,row['operation_id'],'published')
        evidence.append(local)

    # Temporarily free normalized path keys inside the same SQL transaction.
    # A rollback cannot leave these placeholders in a committed generation.
    job.guard()
    with transaction(db):
        if cycle:
            for row,data,_,_,_ in group:
                records.move(db,row['generation_id'],data['path_id'],row['staging_path'])
        for (row,data,_,_,_),stamp in zip(group,evidence):
            remember(db,row,data,stamp)
        job.event('during_sql')
    job.event('after_sql')
