"""Ports for changing the entities and subjects of a database that is the source of truth: one session is one
transaction, so an edit, the entity links it changes and the privacy floor it raises are kept or undone together.
Domain service ring (tach layer `domain_services`)."""

__arbor__ = {"ring": "domain_services"}

from typing import ContextManager, Dict, List, Mapping, Optional, Protocol, Sequence

from knowledge.privacy import privacy
from knowledge.base.build_records import FactId, FactText
from knowledge.base.build_steps_port import UnitOfWork
from knowledge.entities.entity_rules import Entity


class CurationSession(Protocol):
    """Nothing is kept unless `unit_of_work` commits before the session is left."""
    unit_of_work: UnitOfWork

    def entities(self) -> List[Entity]:
        """The stored entities."""
    def replace_entities(self, entities: Sequence[Entity]) -> None:
        """The stored entities become exactly these."""
    def fact_texts(self) -> List[FactText]:
        """Every fact's free text."""
    def replace_links(self, fact_id: FactId, entity_keys: Sequence[str]) -> None:
        """The fact's entity links become exactly these."""
    def subject_entries(self) -> List[dict]:
        """Every stored subject as a subjects.json entry."""
    def write_subject(self, entry: Mapping) -> None:
        """Store the entry's parent, description, deprecation, replacement and aliases on the subject of that name."""
    def rename_subject(self, old: str, new: str) -> None:
        """Give the subject a new name and keep the old one as its alias."""
    def subject_parents(self) -> Dict[str, Optional[str]]:
        """{subject name: parent name or None}."""
    def deprecated_subjects(self) -> Sequence[str]:
        """Names of the deprecated subjects."""
    def merge_subjects(self, old: str, into: str, into_parent: Optional[str]) -> int:
        """Move everything filed under `old` to `into`, leave `old` as its alias, set `into`'s parent to
        `into_parent`; return how many facts moved."""
    def apply_privacy(self, rules: privacy.Rules) -> int:
        """Re-apply the privacy rules to every fact and its history; return how many facts were raised."""


class CurationStore(Protocol):
    """Opens curation sessions."""
    def session(self) -> ContextManager[CurationSession]:
        """Raises CurationError for a database that is not the source of truth, or one that refuses a write."""


class CurationError(Exception):
    """A change was refused or could not be stored; nothing was changed."""
