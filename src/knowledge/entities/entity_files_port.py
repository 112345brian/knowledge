"""Port for the persisted entity file: the I/O only. What an edit does to the entities is in entity_rules."""

__arbor__ = {"ring": "domain_services"}

from typing import Any, Iterable, Optional, Protocol, Sequence
from knowledge.entities.entity_rules import Entity
from knowledge.base.private_git_port import PrivateGit
from knowledge.base import build_records as r
from knowledge.entities import entity_rules


class EntityFileReader(Protocol):
    """Reading entities.json as values: the file half of `entity_files_port.EntityRepository`, which satisfies it."""
    def read_file(self, path: str) -> Optional[Sequence[Entity]]:
        """None when the file is absent; a bad file raises `entity_rules.EntitiesError`."""


class EntityFiles(Protocol):
    def save(self, entities, path) -> None: ...
    def edit_file(self, edit, what, message, allow_dirty=False, dry_run=False, *, path, git: PrivateGit) -> Any: ...


class EntityRepository(Protocol):
    def read_file(self, path: str) -> Optional[Sequence[entity_rules.Entity]]:
        """entities.json as values, None when the file is absent; a bad file raises."""
    def add(self, entity: entity_rules.Entity) -> r.EntityRowId:
        """The entity row and its alias rows (normalized names)."""
    def fact_texts(self) -> Iterable[r.FactText]: ...
    def link_fact(self, fact_id: r.FactId, entity_row_id: r.EntityRowId) -> None: ...
    def fact_visibility(self, fact_id: r.FactId) -> Optional[str]: ...
