"""Bound the actual encoded SSH input and the work lost after interruption."""
import base64
import json

from .models import relative

WIRE_LIMIT = 65536
HASH_TARGET = 256 * 1024**2
RETRIES = (2,5)
TIMEOUT = {'metadata':90, 'hash':3600}


def batches(root, sizes, hashing):
    """Yield (ordered names, Base64 JSON line). Large singletons are allowed."""
    limit = 100 if hashing else 250
    names, parts, length, total = [], [], 2, 0
    # Reserve a newline and complete Base64 quanta before grouping names.
    capacity = ((WIRE_LIMIT-1)//4)*3
    for name,size in sizes.items():
        if type(size)!=int or size<0:
            raise ValueError('Invalid inventory size')
        part = json.dumps((root+'/'+relative(name)).replace('/','\\')).encode()
        if len(part)+2>capacity:
            raise ValueError('Windows path exceeds wire limit')
        if names and (len(names)>=limit or length+1+len(part)>capacity or
                      (hashing and total+size>HASH_TARGET)):
            yield names,base64.b64encode(b'['+b','.join(parts)+b']')+b'\n'
            names, parts, length, total = [], [], 2, 0
        length += len(part)+bool(parts)
        parts.append(part)
        names.append(name)
        total += size
    if names:
        yield names,base64.b64encode(b'['+b','.join(parts)+b']')+b'\n'
