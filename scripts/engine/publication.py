"""Publish one verified file, retaining any displaced version on the same disk."""
import json
import shutil

from catalog import operations, records, transaction, uid, now
from catalog.connection import require
from integrity import Stamp
from integrity.verification import identity
from .staging import flush


def remember(db, row, data, local, archived=None):
    """Commit only evidence already verified outside SQLite, never transfer inside a transaction."""
    gen = row['generation_id']
    source = Stamp(**data['stamp'])
    version = row['new_version_id']
    if archived is not None:
        old = data['path_id']
        records.archive(db,gen,old,now(),data['days'])
        records.observe(db,old,'sync',bytes.fromhex(data['old_digest']),archived)
    if row['kind']=='copy':
        records.accept(db,gen,version,source.size,row['expected_digest'],data['method'],
                       now(),source.created,source.modified,source.changed)
        path_id = uid()
        records.place(db,gen,path_id,version,row['target_path'])
    else:
        path_id = data['path_id']
        if row['kind']=='move':
            records.move(db,gen,path_id,row['target_path'])
    records.remember(db,gen,path_id,source)
    records.observe(db,path_id,data['check'],row['expected_digest'],local)
    operations.advance(db,row['operation_id'],'complete')


def complete(job, row, data, local, archived=None):
    """A process death during this short transaction leaves publication replayable."""
    job.guard()
    with transaction(job.db):
        remember(job.db,row,data,local,archived)
        job.event('during_sql')
    job.mark('committed', row['target_path'])
    job.event('after_sql')


def admit(job, row):
    """Coordinator checks the original layout before authorizing any worker."""
    store = job.store
    data = json.loads(row['source_identity'])
    name = row['target_path']
    job.stable(name, data)
    current = store.path('current/' + name, True)
    old = data['local']
    if old:
        history = store.path('history/' + row['generation_id'] + '/' + name, True)
        require(not history.exists(), 'History collision')
    require(identity(current) == tuple(old) if old else not current.exists(),
            'Unplanned current state')
    candidate = store.path(row['staging_path'] + '/candidate')
    if row['phase'] == 'pending':
        require(not candidate.parent.exists(), 'Staging collision')
        operations.advance(job.db, row['operation_id'], 'copying')
    else:
        require(row['phase'] == 'copying', 'Unexpected transfer phase')
    # The shared staging parent may not exist on a fresh pair. Create it
    # and the private slot on this single writer before any parallel opens.
    store.path(row['staging_path'] + '/part', True)
    return candidate.exists()


def counter(job, name, stage):
    """Convert block deltas to absolute positions for one worker."""
    position = 0

    def report(count):
        nonlocal position
        position += count
        job.progress.update(name, stage, position)

    return report


def receive(job, row):
    """Transfer worker owns only its private partial, never a catalog handle."""
    data = json.loads(row['source_identity'])
    size = data['stamp']['size']
    name = row['target_path']

    def write(stream):
        """Independent copy for duplicate bytes. Never link writable files."""
        if data['action'] == 'REUSED':
            source = job.store.path('current/' + row['source_path'])
            job.store.check(source, row['expected_digest'], size, data['reuse_stamp'])
            with source.open('rb') as incoming:
                shutil.copyfileobj(incoming, stream, 256 * 1024)
        else:
            job.transfer(name, stream)

    job.mark('transfer_start', name)
    job.store.receive(row['staging_path'], size, write, counter(job, name, 'transfer'))
    job.mark('transfer_end', name)


def verify(job, row):
    """Return the identity of the independently checked, closed candidate."""
    path = job.store.path(row['staging_path'] + '/candidate')
    size = json.loads(row['source_identity'])['stamp']['size']
    job.mark('verify_start', row['target_path'])
    stamp = job.store.check(path, row['expected_digest'], size,
                            report=counter(job, row['target_path'], 'verify'))
    job.mark('verify_end', row['target_path'])
    return stamp


def publish(job, row, proven=None):
    """Recognize all reachable copy layouts before attempting another mutation.

    A new file has no predecessor. For a replacement the old inode is
    either current, exchanged into staging, or already archived. No other
    combination authorizes overwriting the published file.
    """
    db,store = job.db,job.store
    data = json.loads(row['source_identity'])
    name,op,phase = row['target_path'],row['operation_id'],row['phase']
    expected,size = row['expected_digest'],data['stamp']['size']
    job.stable(name,data)
    current = store.path('current/'+name,True)
    if row['kind']=='verify':
        local = store.check(current,expected,size,data['local'])
        if phase=='pending':
            operations.advance(db,op,'verified')
        job.stable(name,data)
        complete(job,row,data,local)
        return

    slot = row['staging_path']
    candidate = store.path(slot+'/candidate')
    old = data['local']
    history = store.path('history/'+row['generation_id']+'/'+name,True) if old else None
    old_hash = bytes.fromhex(data['old_digest']) if old else None

    # A worker's result can advance only this exact candidate. Recovery
    # without a live worker result must re-read the file below.
    if proven is not None:
        require(identity(candidate) == proven, 'Staged identity changed')
        operations.advance(db, op, 'verified')
        job.event('verified')
        phase = 'verified'

    # Exchange is preferred. If the filesystem lacks it, archive first
    # with NOREPLACE. The resulting empty current slot is recoverable.
    if phase=='verified':
        if candidate.exists() and (not current.exists() or
                (old and identity(current)==tuple(old))):
            new_stamp = proven or store.check(candidate,expected,size)
            require(identity(candidate)==new_stamp,'Staged identity changed')
            before = None
            if current.exists():
                require(old is not None,'Unexpected new target')
                require(not history.exists(),'Unexpected existing archive')
                before = store.check(current,old_hash,old[2],old)
            elif old:
                require(history.exists() and identity(history)[:2]==tuple(old[:2]),
                        'Missing previous version')
                store.check(history,old_hash,old[2])
            job.stable(name,data)
            job.event('before_publish')
            if before is not None:
                if not store.shift(candidate,current,new_stamp,before):
                    store.shift(current,history,before)
                    job.event('archive_first')
                    store.shift(candidate,current,new_stamp)
            else:
                store.shift(candidate,current,new_stamp)
            job.mark('published', name)
            job.event('after_publish')
            require(identity(current)[:4]==new_stamp[:4],'Unexpected published identity')
            local = identity(current)
        else:
            # Crash after rename but before recording published. Require
            # both sides of the exchange, including the original inode.
            local = store.check(current,expected,size)
        require(not candidate.exists() if not old else candidate.exists()!=history.exists(),
                'Ambiguous publication evidence')
        flush(current.parent)
        flush(candidate.parent)
        operations.advance(db,op,'published')
    else:
        require(phase=='published','Unexpected publication phase')
        local = store.check(current,expected,size)

    archived = None
    if old:
        require(candidate.exists()!=history.exists(),'Missing or duplicated predecessor')
        prior = candidate if candidate.exists() else history
        require(identity(prior)[:2]==tuple(old[:2]),'Unexpected predecessor identity')
        evidence = store.check(prior,old_hash,old[2])
        if prior==candidate:
            store.shift(candidate,history,evidence)
            job.event('during_archive')
        flush(history.parent)
        flush(candidate.parent)
        archived = identity(history)
        require(archived[:4]==evidence[:4],'Archive changed')
    require(not candidate.exists() and identity(current)==local,'Publication changed')
    job.stable(name,data)
    complete(job,row,data,local,archived)
