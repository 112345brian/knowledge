"""Ports for loading facts and saving their next revisions, wherever facts are kept: the entry files and revision log
today, the database once it is the source of truth.

A use case loads, decides, then writes through one `FactChange`: `begin`, `append_revision` once per fact, `publish`.
Every one of those answers with a result, never an exception: a refusal, an unusable store, and "saved but not
published" (a failed git commit, a normal database that could not be rebuilt) are all reported.
"""

__arbor__ = {"ring": "domain_services"}

from dataclasses import dataclass, field
from typing import List, Mapping, Optional, Protocol, Sequence

import privacy
from build_records import FactId, FactText
from clock_port import Clock
from entity_rules import Entity
from fact_save import Snapshot
from revisions import RevisionResult


@dataclass(frozen=True)
class Loaded:
    ok: bool
    snapshot: Optional[Snapshot] = None
    errors: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class Found:
    """What a fact id names: `source_key` (None when the fact has none) if `found`, or why it cannot be looked up."""
    found: bool = False
    source_key: Optional[str] = None
    problem: Optional[str] = None


@dataclass(frozen=True)
class FloorContext:
    """The privacy rules and the subject tree they apply to (`parents` None: no tree at hand)."""
    rules: Optional[privacy.Rules] = None
    parents: Optional[Mapping[str, Optional[str]]] = None
    problem: Optional[str] = None


@dataclass(frozen=True)
class Published:
    """What `publish` did. `problem` set means the revisions ARE saved `where` but are not published: it is the
    rest of that sentence, e.g. "NOT committed: ..."."""
    where: str
    commit: Optional[str] = None
    detached: bool = False
    problem: Optional[str] = None


class FactChange(Protocol):
    """One operation's writes: any number of revisions, then one `publish`."""

    def append_revision(self, source_key: str, changes: Mapping[str, object], reason: str, via: str,
                        session_id: Optional[str] = None, expect: Optional[Mapping[str, object]] = None, *,
                        clock: Clock) -> RevisionResult:
        """Save the fact's next revision, all or nothing. `expect` is checked against the current fact under the
        same lock as the write."""

    def publish(self, message: str) -> Published:
        """Make what was saved visible: `message` describes it. Call it after at least one revision was saved."""


@dataclass(frozen=True)
class Begun:
    ok: bool
    change: Optional[FactChange] = None
    notes: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


class FactRepository(Protocol):
    def get(self, source_key: str) -> Optional[Mapping[str, object]]:
        """The fact as it stands (its latest revision), or None."""

    def history(self, source_key: str) -> List[Mapping[str, object]]:
        """Every revision of the fact, oldest first; empty for an unknown key."""

    def load(self) -> Loaded:
        """Every fact as it stands."""

    def key_for_id(self, fact_id: int) -> Found:
        """The source_key of the fact with this database id."""

    def floor_context(self, require_tree: bool) -> FloorContext:
        """What a decision about visibility is made from. `require_tree`: a missing subject tree is a problem."""

    def begin(self, publish: bool = True, allow_dirty: bool = False) -> Begun:
        """Get ready to write. Where publishing means a git commit, a dirty tree is refused here unless
        `allow_dirty`, and `publish=False` leaves git alone."""


class FactEntityLinks(Protocol):
    """The entity links of one fact in a database that is the source of truth."""
    def fact_text(self, source_key: str) -> FactText: ...

    def entities(self) -> Sequence[Entity]: ...

    def replace_links(self, fact_id: FactId, entity_keys: Sequence[str]) -> None:
        """The fact's links become exactly these entities, all or nothing."""


class FactRepositories(Protocol):
    def open(self, data_dir: str, db: object = None) -> FactRepository:
        """The facts of the private data directory `data_dir` (review and lifecycle calls may each name their own).
        `db` is the built database (a connection or a path), for fact ids and the subject tree."""
