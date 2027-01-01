"""Deterministic one-to-one matching and grouping. Never rename any files."""
from collections import defaultdict
from pathlib import PurePosixPath


def pair_moves(old, sources, hashes, missing, added):
    """Prefer real file IDs before assigning identical copies by stable path order.

    Reserve identity matches globally first. Otherwise an early ambiguous
    duplicate could consume the best origin for a later exact match.
    """
    remaining = set(missing)
    moves = {}
    # With duplicate bytes and changed IDs, preserve names within moved
    # subtrees where possible before falling back to lexical matching.
    for priority in ('identity','parent-and-name','basename','digest'):
        def hint(name,identity):
            if priority=='identity':
                return identity
            if priority=='parent-and-name':
                return tuple(name.split('/')[-2:])
            if priority=='basename':
                return name.split('/')[-1]
            return None

        groups = defaultdict(list)
        for name in sorted(remaining,reverse=True):
            row = old[name]
            identity = row.source.identity if row.source else None
            if priority=='identity' and not identity:
                continue
            groups[row.local[2],row.digest,hint(name,identity)].append(name)
        for name in sorted(added-moves.keys()):
            stamp = sources[name]
            key = stamp.size,hashes.get(name),hint(name,stamp.identity)
            if groups.get(key):
                moves[name] = groups[key].pop()
                remaining.remove(moves[name])
    return moves


def swaps(old, sources, hashes, modified):
    """Only recognize closed permutations of unique file identities and proven bytes."""
    origins = defaultdict(list)
    for name in sorted(modified):
        record = old[name]
        if record.source and record.source.identity:
            origins[record.source.identity].append(name)
    links = {}
    for name in modified:
        options = origins[sources[name].identity]
        if len(options)==1:
            origin = options[0]
            if origin!=name and old[origin].digest==hashes.get(name) and old[origin].local[2]==sources[name].size:
                links[name] = origin
    visited,cycles = set(),[]
    for start in sorted(links):
        chain = {}
        node = start
        while node in links and node not in visited:
            visited.add(node)
            chain[node] = len(chain)
            node = links[node]
        if node in chain:
            cycles.append(list(chain)[chain[node]:])
    return cycles


def directory_groups(moves, source, source_dirs, existing, local_dirs):
    """Group only whole, disjoint subtrees including empty descendants.

    Index every descendant once per ancestor. Comparing subtree counts and
    identical suffixes avoids scanning the whole inventory per directory.
    """
    def index(files,dirs):
        by_dir = defaultdict(set)
        for entry in set(files)|dirs:
            for parent in PurePosixPath(entry).parents:
                if str(parent)!='.':
                    by_dir[str(parent)].add(entry)
        return by_dir

    if not moves:
        return []
    old,new = index(existing,local_dirs),index(source,source_dirs)
    groups,covered = [],set()
    for src in sorted(local_dirs-source_dirs,key=lambda x:(x.count('/'),x)):
        if src in covered or src in source:
            continue
        first = min((n for n in old[src] if n in existing),default=None)
        if first is None or first not in moves:
            continue
        tail = first[len(src):]
        if not moves[first].endswith(tail):
            continue
        dst = moves[first][:-len(tail)]
        if (dst not in source_dirs or dst in local_dirs or dst in existing or
                len(new[dst])!=len(old[src]) or dst.startswith(src+'/') or src.startswith(dst+'/')):
            continue
        if all((moves.get(n)==dst+n[len(src):] if n in existing
                else dst+n[len(src):] in source_dirs) for n in old[src]):
            groups.append((src,dst))
            covered.update(old[src])
    return groups
