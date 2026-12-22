"""Ports of the refresh: the merge session over the live and scratch databases, and the scratch build itself."""

__arbor__ = {"ring": "domain_services"}

from typing import Any, ContextManager, Dict, List, Mapping, Protocol, Sequence, Set

import privacy


class RefreshSession(Protocol):
    """One merge, all or nothing: the session keeps its changes when it is left normally, and undoes all of them when
    an exception leaves it."""
    def tables(self) -> Sequence[str]:
        """The tables both databases have."""
    def versions(self) -> Sequence[int]:
        """Schema version of (live, scratch)."""
    def live_rows(self, table: str) -> List[Dict[str, Any]]: ...
    def scratch_rows(self, table: str) -> List[Dict[str, Any]]:
        """Rows of the scratch build, without `_rowid`."""
    def aliases(self, spec_aliases: str) -> Mapping[str, Any]: ...
    def subjects_with_facts(self) -> Set[int]:
        """Ids of the live subjects any fact is filed under."""
    def insert(self, table: str, row: Mapping[str, Any]) -> Any:
        """Insert `row` without its id; return the new id (rowid)."""
    def update(self, table: str, rowid: Any, changes: Mapping[str, Any]) -> None: ...
    def delete(self, table: str, rowid: Any) -> None: ...
    def derive(self, statement: str) -> None: ...
    def apply_privacy(self, rules: privacy.Rules) -> int:
        """Re-apply the privacy rules to every fact and its history; return how many facts were raised."""
    def broken_references(self) -> int: ...


class RefreshStore(Protocol):
    def application_id(self) -> int: ...
    def session(self, scratch_path: str) -> ContextManager[RefreshSession]: ...


class ScratchBuild(Protocol):
    def build(self) -> str:
        """Build the input files into a new temporary database; return its path."""
    def discard(self, path: str) -> None: ...
