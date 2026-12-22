"""Ports for loading a fact and saving its next revision, wherever facts are kept: the entry files and revision log
today, the database once it is the source of truth."""

__arbor__ = {"ring": "domain_services"}

from typing import List, Mapping, Optional, Protocol, Sequence

from build_records import FactId, FactText
from clock_port import Clock
from entity_rules import Entity
from revisions import RevisionResult


class FactRepository(Protocol):
    def get(self, source_key: str) -> Optional[Mapping[str, object]]:
        """The fact as it stands (its latest revision), or None."""

    def history(self, source_key: str) -> List[Mapping[str, object]]:
        """Every revision of the fact, oldest first; empty for an unknown key."""

    def append_revision(self, source_key: str, changes: Mapping[str, object], reason: str, via: str,
                        session_id: Optional[str] = None, expect: Optional[Mapping[str, object]] = None, *,
                        clock: Clock) -> RevisionResult:
        """Save the fact's next revision, all or nothing. A refusal is a result with `ok` False, never an
        exception. `expect` is checked against the current fact under the same lock as the write."""


class FactEntityLinks(Protocol):
    """The entity links of one fact in a database that is the source of truth."""
    def fact_text(self, source_key: str) -> FactText: ...

    def entities(self) -> Sequence[Entity]: ...

    def replace_links(self, fact_id: FactId, entity_keys: Sequence[str]) -> None:
        """The fact's links become exactly these entities, all or nothing."""


class FactRepositories(Protocol):
    def in_data_dir(self, data_dir: str) -> FactRepository:
        """The facts of the private data directory `data_dir`; review and lifecycle calls may each name their own."""
