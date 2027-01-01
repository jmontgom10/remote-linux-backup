"""Small value types exchanged by the inventory, matcher and reporting layers."""
from dataclasses import dataclass, field
from integrity import Stamp


@dataclass(frozen=True)
class Accepted:
    """Latest accepted path metadata plus the immutable version digest."""
    source: Stamp | None
    local: tuple
    digest: bytes


@dataclass(frozen=True)
class Action:
    """One source outcome or unmatched old path. Origin identifies reusable bytes."""
    kind: str
    name: str
    size: int
    origin: str | None = None
    replaced: int = 0


@dataclass
class Proposal:
    """Advisory only. No row constitutes approval for a filesystem change."""
    actions: list = field(default_factory=list)
    blockers: list = field(default_factory=list)
    directories: list = field(default_factory=list)
    cycles: list = field(default_factory=list)
    budget: int = 0

    @property
    def network(self):
        """File payload required for new content, excluding protocol overhead."""
        return sum(a.size for a in self.actions if a.kind in ('NEW','MODIFIED'))

    @property
    def reused(self):
        """Verified bytes redirected or independently copied on this device."""
        return sum(a.size for a in self.actions if a.kind in ('MOVED','REUSED'))

    @property
    def history(self):
        """Logical growth of history. These bytes already occupy disk space."""
        return sum(a.replaced for a in self.actions)

    @property
    def additional(self):
        """All incoming versions coexist with their retained predecessors."""
        return self.network+sum(a.size for a in self.actions if a.kind=='REUSED')
