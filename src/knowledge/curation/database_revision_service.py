"""Adding a fact or saving its next revision to the database that is the source of truth, with what has to follow: the use case.
Application ring (tach layer `application`).

The repository writes the revision and the privacy floor in one transaction. After it, the fact's entity links are
made to match its new text and knowledge-normal.db is rebuilt (added facts: once, at `publish`, however many there
were; until then the old normal database lacks them, which hides nothing it should hide). If either fails the normal database is removed, since
an old one could still serve what was just retracted or made private. The revision stays saved, and `publish` says the
rest was not done.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass
from typing import Callable, ContextManager, List, Sequence, TypeVar

from knowledge.entities import entity_link_rules
from knowledge.build.build_port import BuildOutputs
from knowledge.build.build_rules import NormalBuildError
from knowledge.facts.fact_repository_port import Added, Begun, FactChange, FactEntityLinks, FactRepository, Published
from knowledge.facts.revisions import RevisionResult


@dataclass(frozen=True)
class DatabaseRevisionDeps:
    """The bare database repository, the fact's entity links and the normal database outputs."""

    repository: FactRepository
    entity_links: FactEntityLinks
    outputs: BuildOutputs


_Result = TypeVar("_Result", Added, RevisionResult)

class PublishedFactRepository:
    """`fact_repository_port.FactRepository` over a live database and its normal database."""

    def __init__(self, deps: DatabaseRevisionDeps, db_path: str, db_dir: str,
                 rebuild_lock: Callable[[], ContextManager]):
        self._deps, self.path, self._dir, self._rebuild_lock = deps, db_path, db_dir, rebuild_lock

    def get(self, source_key):
        """The fact as it stands, or None."""
        return self._deps.repository.get(source_key)

    def history(self, source_key):
        """Every revision of the fact, oldest first."""
        return self._deps.repository.history(source_key)

    def load(self):
        """Every fact as it stands."""
        return self._deps.repository.load()

    def key_for_id(self, fact_id):
        """The source_key of the fact with this id."""
        return self._deps.repository.key_for_id(fact_id)

    def floor_context(self, require_tree):
        """The privacy rules and subject tree."""
        return self._deps.repository.floor_context(require_tree)

    def citekey_problem(self, citekey):
        """(error, note) for a cited source."""
        return self._deps.repository.citekey_problem(citekey)

    def canonical_subject(self, subject):
        """The subject a new fact is filed under."""
        return self._deps.repository.canonical_subject(subject)

    def subject_tree(self):
        """The subject tree."""
        return self._deps.repository.subject_tree()

    def recorded(self):
        """The facts a new one is compared with."""
        return self._deps.repository.recorded()

    def source_notes(self):
        """Every fact's original notes."""
        return self._deps.repository.source_notes()

    def begin(self, publish=True, allow_dirty=False):
        """Writes that bring the links and the normal database up to date."""
        begun = self._deps.repository.begin(publish, allow_dirty)
        if not begun.ok or begun.change is None:
            return begun
        return Begun(True, _PublishedChange(self, begun.change), begun.notes, stored_in=begun.stored_in)

    def write(self, write: Callable[[], _Result], written: Callable[[_Result], Sequence[str]], rebuild=True):
        """(result, why it is not published or None) for one write of `write()`, under the rebuild lock.
        `written(result)` names the source keys it saved. With `rebuild` false the normal database is left for
        `rebuild_normal`."""
        result, problem = None, None
        try:
            with self._rebuild_lock():
                result = write()
                keys = written(result)
                if keys:
                    self._publish(keys, rebuild)
        except Exception as e:      # the port answers with a result, whatever failed
            if result is None or not result.ok:
                return None, str(e)
            problem = str(e)
        return result, problem

    def rebuild_normal(self):
        """Why the normal database could not be rebuilt under the rebuild lock, or None."""
        try:
            with self._rebuild_lock():
                self._publish((), True)
        except Exception as e:
            return str(e)
        return None

    def _publish(self, source_keys, rebuild):
        try:
            for source_key in source_keys:
                self._relink(source_key)
            if rebuild:
                self._deps.outputs.build_normal(self.path, self._dir)
        except BaseException as e:
            self._deps.outputs.discard_normal(self._dir)
            if isinstance(e, Exception):
                raise NormalBuildError(e, published=True) from e
            raise

    def _relink(self, source_key):
        fact = self._deps.entity_links.fact_text(source_key)
        entities = [e.to_dict() for e in self._deps.entity_links.entities()]
        self._deps.entity_links.replace_links(fact.fact_id, entity_link_rules.mentioned(fact.texts, entities))


class _PublishedChange:
    def __init__(self, repository: PublishedFactRepository, change: FactChange):
        self._repository, self._change, self._problem = repository, change, None
        self._stale = False

    def append_records(self, records, reject=None):
        def keys(added):
            left_out = {i for i, _ in added.rejected}
            return [str(r["source_key"]) for i, r in enumerate(records) if added.ok and i not in left_out]
        saved: List[str] = []

        def remember(result):
            saved.extend(keys(result))
            return saved
        added, problem = self._repository.write(lambda: self._change.append_records(records, reject), remember,
                                                rebuild=False)
        self._stale = self._stale or bool(saved)
        if added is None:
            return Added(False, errors=[problem])
        self._problem = self._problem or problem
        return added

    def append_revision(self, source_key, changes, reason, via, session_id=None, expect=None, *, clock):
        result, problem = self._repository.write(
            lambda: self._change.append_revision(source_key, changes, reason, via, session_id, expect, clock=clock),
            lambda saved: [source_key] if saved.ok else [])
        if result is None:
            return RevisionResult(False, [problem])
        self._problem = self._problem or problem
        return result

    def publish(self, message):
        # after a failure the normal database stays removed: a rebuild could serve a fact whose links are wrong
        if self._stale and self._problem is None:
            self._problem = self._repository.rebuild_normal()
        self._stale = False
        problem = None if self._problem is None else f"NOT published: {self._problem}"
        return Published(str(self._repository.path), problem=problem, detail=problem)
