"""Ports for loading facts, adding them and saving their next revisions, wherever facts are kept: the entry files and revision log
today, the database once it is the source of truth.

A use case loads, decides, then writes through one `FactChange`: `begin`, `append_records` (new facts) or
`append_revision` once per fact, then `publish`.
Every one of those answers with a result, never an exception: a refusal, an unusable store, and "saved but not
published" (a failed git commit, a normal database that could not be rebuilt) are all reported.
"""

__arbor__ = {"ring": "domain_services"}

from dataclasses import dataclass, field
from typing import Callable, List, Mapping, Optional, Protocol, Sequence, Set, Tuple

from knowledge.privacy import privacy
from knowledge.base.build_records import FactId, FactText
from knowledge.base.clock_port import Clock
from knowledge.entities.entity_rules import Entity
from knowledge.facts.fact_save import Snapshot
from knowledge.facts.revisions import RevisionResult
from knowledge.base import build_records as r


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
class Fetched:
    """One fact as it stands: `fact` None when there is no such fact, `errors` when it could not be read."""
    ok: bool
    fact: Optional[Mapping[str, object]] = None
    errors: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class History:
    """One fact's revisions, oldest first: empty when there is no such fact, `errors` when they could not be read."""
    ok: bool
    revisions: List[Mapping[str, object]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class FloorContext:
    """The privacy rules and the subject tree they apply to (`parents` None: no tree at hand)."""
    rules: Optional[privacy.Rules] = None
    parents: Optional[Mapping[str, Optional[str]]] = None
    problem: Optional[str] = None


@dataclass(frozen=True)
class SubjectTree:
    """The subjects a new fact's privacy is resolved against: `known` None when there is nothing to compare with."""
    parents: Mapping[str, Optional[str]] = field(default_factory=dict)
    known: Optional[Set[str]] = None
    problem: Optional[str] = None


@dataclass(frozen=True)
class Recorded:
    """Facts as they were first recorded."""
    ok: bool
    records: List[Mapping[str, object]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class Added:
    """What `append_records` did. Nothing was written when `ok` is False; `rejected` names the records left out."""
    ok: bool
    rejected: List[Tuple[int, str]] = field(default_factory=list)
    total: Optional[int] = None
    errors: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class Published:
    """What `publish` did. `problem` set means the revisions ARE saved `where` but are not published: it is the
    rest of that sentence, e.g. "NOT committed: ..."; `detail` is the reason alone."""
    where: str
    commit: Optional[str] = None
    detached: bool = False
    problem: Optional[str] = None
    detail: Optional[str] = None


class FactChange(Protocol):
    """One operation's writes: any number of new facts and revisions, then one `publish`."""

    def append_records(self, records: Sequence[Mapping[str, object]],
                       reject: Optional[Callable[[list, Mapping[str, object]], Optional[str]]] = None) -> Added:
        """Add these fact entries (`new_fact.build_entry`) in one all-or-nothing write. `reject(recorded, entry)`
        runs under the write lock for each in order, `recorded` including those accepted before it, and a
        returned reason leaves that entry out."""

    def append_revision(self, source_key: str, changes: Mapping[str, object], reason: str, via: str,
                        session_id: Optional[str] = None, expect: Optional[Mapping[str, object]] = None, *,
                        clock: Clock) -> RevisionResult:
        """Save the fact's next revision, all or nothing. `expect` is checked against the current fact under the
        same lock as the write."""

    def publish(self, message: str) -> Published:
        """Make what was written visible: `message` describes it. Call it after the writes."""


@dataclass(frozen=True)
class Begun:
    ok: bool
    change: Optional[FactChange] = None
    notes: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    repo: Optional[str] = None      # the git repository publishing will commit to, where publishing is a commit
    stored_in: Optional[str] = None     # the database written, where saving is the whole job (nothing to commit)


class FactRepository(Protocol):
    def get(self, source_key: str) -> Fetched:
        """The fact as it stands (its latest revision)."""

    def history(self, source_key: str) -> History:
        """Every revision of the fact, oldest first."""

    def load(self) -> Loaded:
        """Every fact as it stands."""

    def key_for_id(self, fact_id: int) -> Found:
        """The source_key of the fact with this database id."""

    def floor_context(self, require_tree: bool) -> FloorContext:
        """What a decision about visibility is made from. `require_tree`: a missing subject tree is a problem."""

    def citekey_problem(self, citekey: str) -> Tuple[Optional[str], Optional[str]]:
        """(error, note) for a source a new fact cites."""

    def canonical_subject(self, subject: str) -> Tuple[str, List[str], Optional[str]]:
        """(the subject a new fact is filed under, notes, error): an alias resolves, a deprecated one is refused."""

    def subject_tree(self) -> SubjectTree:
        """The subject tree a new fact's privacy is resolved against."""

    def recorded(self) -> Recorded:
        """The entries a new fact is compared with: {source_key, subject, statement}."""

    def source_notes(self) -> Recorded:
        """Every fact's original {source_key, notes}."""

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
    def open(self, data_dir: str, db: object = None, facts_file: Optional[str] = None) -> FactRepository:
        """The facts of the private data directory `data_dir` (review and lifecycle calls may each name their own).
        `db` is the built database (a connection or a path), for fact ids, sources and the subject tree; `facts_file` is
        where new facts go in the file storage (general_facts.json in `data_dir` unless given)."""


class RevisionRepository(Protocol):
    def insert(self, fact_id: r.FactId, revision: Mapping[str, object]) -> None:
        """One revision-history row from a full revision snapshot (revisions.REVISION_KEYS)."""
    def fact_ids_by_source_key(self) -> Mapping[str, r.FactId]: ...
    def first_revisions(self) -> Mapping[str, r.FirstRevision]: ...
    def read_log(self, path: str, base: Mapping[str, Mapping[str, object]]) -> Sequence[Tuple[int, Mapping[str, object]]]:
        """[(line number, record)]; a missing file is an empty log, a bad line raises RevisionError naming it."""
    def write_back(self, write: r.RevisionWriteBack) -> None:
        """Write a fact's latest revision into its `facts` row (mutable fields only)."""
    def count(self) -> int: ...
