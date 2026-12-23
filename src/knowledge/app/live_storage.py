"""Composition root for the one question every storage choice asks: is the configured database marked as the source
of truth? Composition root (tach layer `composition`). Also the privacy rules that go with the answer: keywords and
subject tags are the rules file's either way, private entities come from whichever storage holds the entities."""

__arbor__ = {"ring": "composition"}

import contextlib
from dataclasses import replace

from knowledge.database import migration_rules
from knowledge.entities import entity_repository_store
from knowledge.entities import entity_rules
from knowledge.build import local_buildfiles
from knowledge.base import locks
from knowledge.privacy import privacy
from knowledge.entities import privacy_store


def is_live(locations, files=local_buildfiles):
    """Whether the database holds the truth. Asked on each use, so a long-running server follows the mark. Raises
    LiveDatabaseError when it should and is missing or damaged (`migration_rules.database_is_the_truth`)."""
    try:
        application_id = files.application_id(locations.db_path)
    except OSError:
        application_id = None
    marked = [m for m in locations.live_markers if files.exists(m)]
    return migration_rules.database_is_the_truth(application_id, marked, locations.db_path)


def switch_lock_path(locations):
    """The lock the switch holds, and every write to the files holds while it asks whether they are still the truth."""
    return locks.lock_path(locations.live_markers[0])


@contextlib.contextmanager
def files_writer(locations, files=local_buildfiles):
    """Hold the files against a switch for one write; yields why the files may no longer be written, or None."""
    with locks.file_lock(switch_lock_path(locations)):
        yield ("the database became the source of truth while this was waiting; run the command again"
               if is_live(locations, files) else None)


class LiveRules:
    """`privacy_rules_port.Rules` with the private entities of the database at `db_path`."""

    save_rules = staticmethod(privacy_store.save_rules)
    data_dir_of = staticmethod(privacy_store.data_dir_of)
    existing_ancestor = staticmethod(privacy_store.existing_ancestor)
    make_dirs = staticmethod(privacy_store.make_dirs)
    rules_file_exists = staticmethod(privacy_store.rules_file_exists)

    def __init__(self, db_path):
        self._path = db_path

    def load_rules(self, path):
        """Raises PrivacyRulesError when either half cannot be read: fail closed."""
        rules = privacy_store.load_rules(path, with_entities=False)
        try:
            entities = entity_repository_store.read_database(self._path)
        except entity_rules.EntitiesError as e:
            raise privacy.PrivacyRulesError(str(e)) from e
        return replace(rules, entities=entity_rules.private_terms([e.to_dict() for e in entities]))


class ConfiguredRules(LiveRules):
    """The rules for the configured storage: the database's entities when it is live, else entities.json."""

    def __init__(self, locations, files=local_buildfiles):
        super().__init__(locations.db_path)
        self._locations, self._files = locations, files

    def load_rules(self, path):
        """The rules that apply to the storage in use."""
        return super().load_rules(path) if is_live(self._locations, self._files) else privacy_store.load_rules(path)
