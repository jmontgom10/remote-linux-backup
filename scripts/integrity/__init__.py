"""Phase 4 source checks. No connection, activation or settings import at startup."""
from .models import Changed, Mismatch, Reference, Stamp
from .verification import verify, revalidate
from .windows import Windows
from .sftp import SFTP


def source(plan, pair, run, progress=None):
    """Construct exactly the provider selected in a validated schema 2 plan."""
    policy = plan.data['integrity']
    root = pair['source'].replace(chr(92),'/').rstrip('/')
    if policy['source_hash_method']=='sftp':
        return SFTP('desk:/'+root,run)
    return Windows(plan.data['remote'],root,policy,progress)
