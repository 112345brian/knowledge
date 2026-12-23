"""Saving a fact's next revision to the database that is the source of truth, with what has to follow: the use case.
Application ring (tach layer `application`).

The repository writes the revision and the privacy floor in one transaction. After it, the fact's entity links are
made to match its new text and knowledge-normal.db is rebuilt; if either fails the normal database is removed, since
an old one could still serve what was just retracted or made private. The revision stays saved, and `publish` says the
rest was not done.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass
from typing import Callable, ContextManager

import entity_link_rules
from build_port import BuildOutputs
from build_rules import NormalBuildError
from fact_repository_port import Begun, FactChange, FactEntityLinks, FactRepository, Published
from revisions import RevisionResult


@dataclass(frozen=True)
class DatabaseRevisionDeps:
    """The bare database repository, the fact's entity links and the normal database outputs."""

    repository: FactRepository
    entity_links: FactEntityLinks
    outputs: BuildOutputs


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

    def begin(self, publish=True, allow_dirty=False):
        """Writes that bring the links and the normal database up to date."""
        begun = self._deps.repository.begin(publish, allow_dirty)
        if not begun.ok or begun.change is None:
            return begun
        return Begun(True, _PublishedChange(self, begun.change), begun.notes)

    def save(self, change: FactChange, source_key, changes, reason, via, session_id, expect, clock):
        """(result, why it is not published or None) for one revision, under the rebuild lock."""
        result, problem = None, None
        try:
            with self._rebuild_lock():
                result = change.append_revision(source_key, changes, reason, via, session_id, expect, clock=clock)
                if result.ok:
                    self._publish(source_key)
        except Exception as e:      # the port answers with a result, whatever failed
            if result is None or not result.ok:
                return RevisionResult(False, [str(e)]), None
            problem = str(e)
        return result, problem

    def _publish(self, source_key):
        try:
            self._relink(source_key)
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

    def append_revision(self, source_key, changes, reason, via, session_id=None, expect=None, *, clock):
        result, problem = self._repository.save(self._change, source_key, changes, reason, via, session_id, expect, clock)
        self._problem = self._problem or problem
        return result

    def publish(self, message):
        problem = None if self._problem is None else f"NOT published: {self._problem}"
        return Published(str(self._repository.path), problem=problem)
