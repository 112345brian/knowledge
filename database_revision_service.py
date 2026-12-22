"""Saving a fact's next revision to the database that is the source of truth, with what has to follow: the use case.
Application ring (tach layer `application`).

The repository writes the revision and the privacy floor in one transaction. After it, the fact's entity links are
made to match its new text and knowledge-normal.db is rebuilt; if either fails the normal database is removed, since
an old one could still serve what was just retracted or made private. The revision stays saved.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass
from typing import Callable, ContextManager

import entity_link_rules
from build_port import BuildOutputs
from build_rules import NormalBuildError
from fact_repository_port import FactEntityLinks, FactRepository


@dataclass(frozen=True)
class DatabaseRevisionDeps:
    """The bare database repository, the fact's entity links and the normal database outputs."""

    repository: FactRepository
    entity_links: FactEntityLinks
    outputs: BuildOutputs


class PublishedFactRepository:
    """`fact_repository_port.FactRepository` over a live database and its normal database. `append_revision` raises
    NormalBuildError when the revision is saved but the normal database could not be brought up to date."""

    def __init__(self, deps: DatabaseRevisionDeps, db_path: str, db_dir: str,
                 rebuild_lock: Callable[[], ContextManager]):
        self._deps, self.path, self._dir, self._rebuild_lock = deps, db_path, db_dir, rebuild_lock

    def get(self, source_key):
        """The fact as it stands, or None."""
        return self._deps.repository.get(source_key)

    def history(self, source_key):
        """Every revision of the fact, oldest first."""
        return self._deps.repository.history(source_key)

    def append_revision(self, source_key, changes, reason, via, session_id=None, expect=None, *, clock):
        """Save the next revision, then bring the links and the normal database up to date."""
        with self._rebuild_lock():
            result = self._deps.repository.append_revision(source_key, changes, reason, via, session_id, expect, clock=clock)
            if result.ok:
                self._publish(source_key)
        return result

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
