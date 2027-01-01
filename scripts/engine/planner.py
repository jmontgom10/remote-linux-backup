"""Classify snapshots and build an advisory plan, without scheduling writes."""
from collections import defaultdict
from integrity import Reference
from .models import Action, Proposal
from .moves import pair_moves, swaps, directory_groups


def plan(source, local, old, policy, query, confirm, source_dirs=frozenset(), local_dirs=frozenset()):
    """Request hashes only for plausible matches and same-size modifications.

    query receives a subset of sizes for Windows hashing, or is None for
    SFTP-only inventories. confirm proves a local candidate by independent
    read before any reuse claim. Interrupted queries invalidate the plan.
    """
    if not source:
        raise ValueError('Empty source cannot authorize a plan')
    result = Proposal()
    actions = {}
    good = set()
    sizes = set()
    for name in sorted(old.keys()|local.keys()):
        if name not in old:
            kind = 'UNKNOWN'
        elif name not in local:
            kind = 'MISSING_LOCAL'
        elif old[name].local!=local[name]:
            kind = 'LOCAL_CHANGED'
        else:
            good.add(name)
            sizes.add(local[name][2])
            continue
        actions[name] = Action(kind,name,local[name][2] if name in local else old[name].local[2])
        result.blockers.append(f'{kind} {name}')

    # Missing metadata is never a deletion. A changed source and healthy
    # local copy can be classified by comparing the new source digest.
    requests = {}
    tracking = policy['remote']['track_moves']
    reuse = policy['pipeline']['reuse_local_content']
    for name,stamp in sorted(source.items()):
        if name in actions:
            continue
        if stamp is None:
            actions[name] = Action('UNSTABLE',name,0)
            result.blockers.append(f'Unstable source {name}')
        elif name in good and stamp==old[name].source:
            actions[name] = Action('UNCHANGED',name,stamp.size)
        elif query and stamp.size in sizes and (name in good or tracking or reuse):
            requests[name] = stamp.size

    hashes = {}
    if requests:
        replies = query(requests)
        if replies.keys()!=requests.keys():
            raise ValueError('Incomplete source hash batch')
        for name,ref in replies.items():
            if not isinstance(ref,Reference) or ref.stamp!=source[name]:
                actions[name] = Action('UNSTABLE',name,requests[name])
                result.blockers.append(f'Unstable source {name}')
            elif len(ref.digest)!=32:
                raise ValueError('Invalid reference digest')
            else:
                hashes[name] = ref.digest
                if name in good and ref.digest==old[name].digest and requests[name]==local[name][2]:
                    actions[name] = Action('METADATA_ONLY',name,requests[name])

    # All local reuse is conditional on a fresh hash, even for a matching ID.
    # Cache the result for multiple duplicate targets in the same plan.
    checked = set()
    def prove(name):
        if name not in checked:
            if confirm(name,local[name])!=old[name].digest:
                raise ValueError(f'Local digest mismatch at {name!r}')
            checked.add(name)

    missing = good-source.keys()
    added = source.keys()-actions.keys()-good
    modified = (source.keys()&good)-actions.keys()
    moves = {}
    if tracking:
        moves = pair_moves(old,source,hashes,missing,added)
        result.cycles = swaps(old,source,hashes,modified)
        for cycle in result.cycles:
            moves.update(zip(cycle,cycle[1:]+cycle[:1]))
        for name,origin in sorted(moves.items()):
            prove(origin)
            actions[name] = Action('MOVED',name,source[name].size,origin)
        result.directories = directory_groups({v:k for k,v in moves.items()},
                                              source,source_dirs,local,local_dirs)

    # A duplicate receives independent storage. Only borrow from a path
    # that survives unchanged, avoiding dependencies on a pending rename.
    pool = defaultdict(list)
    if reuse:
        for name in sorted(good):
            if name in actions and actions[name].kind in ('UNCHANGED','METADATA_ONLY'):
                pool[local[name][2],old[name].digest].append(name)
    for name in sorted(source.keys()-actions.keys()):
        size = source[name].size
        prior = local[name][2] if name in good else 0
        matches = pool.get((size,hashes.get(name)))
        if matches:
            prove(matches[0])
            actions[name] = Action('REUSED',name,size,matches[0],prior)
        else:
            actions[name] = Action('MODIFIED' if name in good else 'NEW',name,size,replaced=prior)

    deleted = missing-set(moves.values())
    if deleted and any(action.kind=='UNSTABLE' for action in actions.values()):
        # The new name of a moved file might be among the failed reads.
        # Until the inventory stabilizes, leave every unmatched origin alone.
        for name in deleted:
            actions[name] = Action('UNRESOLVED',name,local[name][2])
        deleted = set()
    for name in deleted:
        size = local[name][2]
        actions[name] = Action('DELETED',name,size,replaced=size)
    limits = policy['deletion']
    result.budget = min(limits['maximum'],max(limits['minimum'],len(old)*limits['percent']//100))
    if len(deleted)>result.budget:
        result.blockers.append(f'Deletion budget exceeded ({len(deleted)} > {result.budget})')
    for path in sorted((set(source)&local_dirs)|(source_dirs&set(local))):
        result.blockers.append(f'File/directory collision {path}')
    result.actions = [actions[n] for n in sorted(actions)]
    return result
