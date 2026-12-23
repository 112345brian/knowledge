"""Composition root for where entities and subjects are kept. A database marked as the source of truth is bound here
to database_curation_service and the SQLite adapters; otherwise the edits go to entities.json and subjects.json.
Composition root (tach layer `composition`)."""

__arbor__ = {"ring": "composition"}

import curation_store
import database_curation_service
import entities_store
import entity_migration_rules
import entity_migration_store
import entity_repository_store
import live_storage
import local_buildfiles
import locks
import private_edit_store
import privacy
import privacy_store
import subjects_store
import wiring
from database_curation_service import CurationDeps, CurationResult, CurationTarget
from normal_outputs import NormalOutputs
from snapshot_store import SqliteSnapshots


class DatabaseCuration:
    """The curation use case over the configured database."""

    def __init__(self, locations, clock, files=local_buildfiles):
        rules = live_storage.LiveRules(locations.db_path)
        self.deps = wiring.verify(CurationDeps(
            curation=curation_store.SqliteCurationStore(locations.db_path), rules=rules,
            outputs=NormalOutputs(files, locations, rules_source=rules),
            snapshots=SqliteSnapshots(locations.db_path, files.join(locations.db_dir, "snapshots")), clock=clock))
        self.target = CurationTarget(locations.db_path, locations.db_dir, locations.privacy_rules(),
                                     lambda: locks.file_lock(locks.lock_path(locations.db_path)))

    def edit_entities(self, edit, what, dry_run=False):
        """An entity edit on the database."""
        return database_curation_service.edit_entities(self.deps, self.target, edit, what, dry_run)

    def edit_subjects(self, edit, what, dry_run=False):
        """A subject edit on the database."""
        return database_curation_service.edit_subjects(self.deps, self.target, edit, what, dry_run)

    def reapply_privacy(self):
        """Raise what the current privacy rules cover."""
        return database_curation_service.reapply_privacy(self.deps, self.target)

    def merge_subjects(self, old, into, dry_run=False):
        """Make one subject part of another."""
        return database_curation_service.merge_subjects(self.deps, self.target, old, into, dry_run)


class _Configured:
    def __init__(self, locations, clock):
        self._locations, self._clock = locations, clock

    def _live(self):
        return live_storage.is_live(self._locations)

    def _database(self):
        return DatabaseCuration(self._locations, self._clock)


class ConfiguredEntityFiles(_Configured):
    """`entity_files_port.EntityFiles` and `EntityFileReader` for the storage in use. Live, `path` is ignored."""

    def read_file(self, path):
        """The entities of the storage in use."""
        if not self._live():
            return entity_repository_store.read_file(path)
        return entity_repository_store.read_database(self._locations.db_path)

    def save(self, entities, path):
        """Store exactly these entities."""
        if not self._live():
            return entities_store.save(entities, path)
        self._database().edit_entities(lambda current: (list(entities), True), "replace the entities")

    def edit_file(self, edit, what, message, allow_dirty=False, dry_run=False, *, path, git):
        """Apply a pure entity edit to the storage in use."""
        if not self._live():
            return entities_store.edit_file(edit, what, message, allow_dirty, dry_run, path=path, git=git)
        return self._database().edit_entities(edit, what, dry_run)


class ConfiguredSubjectFiles(_Configured):
    """`subject_files_port.SubjectFiles` for the storage in use."""

    def edit_file(self, edit, what, message, allow_dirty=False, dry_run=False, *, path, git):
        """Apply a pure subject edit to the storage in use."""
        if not self._live():
            return subjects_store.edit_file(edit, what, message, allow_dirty, dry_run, path=path, git=git)
        return self._database().edit_subjects(edit, what, dry_run)

    def merge(self, old, into, dry_run=False):
        """`subject_files_port.SubjectMerge`. With files, subjects.json and the fact files are edited by hand."""
        if not self._live():
            return CurationResult(False, path=self._locations.subjects_file(), stored_in="files", errors=(
                "merging needs a database that is the source of truth; with files, move the facts to the other "
                "subject and list the old name as its alias in subjects.json",))
        return self._database().merge_subjects(old, into, dry_run)


class ConfiguredEntityMigration(_Configured):
    """`entity_migration_port.EntityMigration` for the storage in use. Live, the entities go to the database first
    (never a moment with neither), then the keyword list leaves the rules file."""

    def migrate_keywords(self, allow_dirty=False, dry_run=False, keep_keywords=False, *, git, data_dir):
        """Turn privacy keywords into private entities in the storage in use."""
        if not self._live():
            return entity_migration_store.migrate_keywords(allow_dirty, dry_run, keep_keywords, git=git,
                                                           data_dir=data_dir)
        database = self._database()
        rules_file = self._locations.privacy_rules()
        what, message = "migrate keywords to private entities", "entities: migrate privacy keywords to private entities"
        plans = []

        def plan(current):
            plans.append(entity_migration_rules.plan(privacy_store.load_rules(rules_file, with_entities=False),
                                                     current, keep_keywords))
            return plans[-1].entities, plans[-1].changed

        def rules_change(dry):
            return private_edit_store.edit_files(
                [rules_file],
                lambda: (plans[-1].rules != privacy_store.load_rules(rules_file, with_entities=False), plans[-1].rules),
                lambda rules: privacy_store.save_rules(rules, rules_file), what, message, git, allow_dirty, dry,
                error_types=(privacy.PrivacyRulesError,))

        try:
            preview = database.edit_entities(plan, what, True)
            if not preview.ok or not plans or not plans[-1].changed:
                return preview
            checked = rules_change(True)                        # a dirty private repo stops it before anything
            if not checked.ok or dry_run:
                return checked if not checked.ok else preview
        except privacy.PrivacyRulesError as e:
            return CurationResult(False, path=database.target.db_path, errors=(str(e),))
        saved = database.edit_entities(plan, what)
        if not saved.ok or saved.commit_error:
            return saved
        rules = rules_change(False)
        saved.commit, saved.message, saved.detached = rules.commit, rules.message, rules.detached
        saved.commit_error = rules.commit_error or ("; ".join(rules.errors) or None)
        return saved
