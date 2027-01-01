"""Transport-independent source evidence. No implicit settings or file access."""
from dataclasses import dataclass
from pathlib import PurePosixPath
import re


class Changed(Exception):
    """One source needs a fresh inventory. Never interpret this as deletion."""


class Mismatch(Exception):
    """Stable source and local bytes disagree. Preserve the staging file."""


def relative(name):
    """Require an ordinary relative Windows path expressed with forward slashes."""
    if (not name or name.startswith('/') or str(PurePosixPath(name))!=name
            or re.search(r'[\x00-\x1f\\:*?"<>|]',name)
            or any(not part or part.endswith((' ','.')) or
                   re.fullmatch(r'(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?',part)
                   for part in name.split('/'))):
        raise ValueError('Unsafe Windows path')
    return name


@dataclass(frozen=True)
class Stamp:
    """NTFS times are Unix nanoseconds. SFTP keeps its exact timestamp string."""
    size: int
    modified: int | str
    created: int | None = None
    changed: int | None = None
    identity: str | None = None


@dataclass(frozen=True)
class Reference:
    """A measured digest is provisional until local and final source checks pass."""
    stamp: Stamp
    digest: bytes
    provenance: str
