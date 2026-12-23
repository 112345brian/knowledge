"""Composition root for where entities and subjects are kept. A database marked as the source of truth is bound here
to database_curation_service and the SQLite adapters; otherwise the edits go to entities.json and subjects.json.
Composition root (tach layer `composition`)."""

__arbor__ = {"ring": "composition"}

import contextlib

from knowledge.facts import add_fact_store
from knowledge.database import migration_rules
from knowledge.curation import curation_store
from knowledge.curation import database_curation_service
from knowledge.entities import entities_store
from knowledge.entities import entity_migration_rules
from knowledge.entities import entity_migration_store
from knowledge.recall import entity_queries_store
from knowledge.entities import entity_repository_store
from knowledge.build import fact_ingest_decisions
from knowledge.app import live_storage
from knowledge.build import local_buildfiles
from knowledge.base import locks
from knowledge.base import private_edit_store
from knowledge.privacy import privacy
from knowledge.entities import privacy_store
from knowledge.cutover import side_by_side_store
from knowledge.subjects import subjects_store
from knowledge.app import wiring
from knowledge.curation.database_curation_service import CurationDeps, CurationResult, CurationTarget
from knowledge.app.normal_outputs import NormalOutputs
from knowledge.database.snapshot_store import SqliteSnapshots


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

    def rename_subject(self, edit, old, new, what, dry_run=False):
        """A subject rename on the database."""
        return database_curation_service.rename_subject(self.deps, self.target, edit, old, new, what, dry_run)

    def merge_subjects(self, old, into, dry_run=False):
        """Make one subject part of another."""
        return database_curation_service.merge_subjects(self.deps, self.target, old, into, dry_run)


@contextlib.contextmanager
def _files_writer(locations):
    """`live_storage.files_writer` for the commands, which answer a refusal by stopping."""
    with live_storage.files_writer(locations) as refused:
        if refused:
            raise migration_rules.LiveDatabaseError(refused)
        yield


def _took_effect(result):
    """Whether a files write changed anything: a save answers None, an edit may be refused or find nothing to do."""
    return result is None or (result.ok and result.changed)


def _problem(result):
    """Why a curation change on the second database did not fully happen, or None."""
    return "; ".join(result.errors) if not result.ok else result.commit_error


class _Configured:
    def __init__(self, locations, clock):
        self._locations, self._clock = locations, clock

    def _live(self):
        return live_storage.is_live(self._locations)

    def _database(self):
        return DatabaseCuration(self._locations, self._clock)

    def _mirrored(self, kind, dry_run, write, repeat):
        """`write()` on the files; in a side-by-side period, `repeat(second database's curation)` after it."""
        second = side_by_side_store.Shadow(self._locations)
        with second.writing():
            with _files_writer(self._locations):
                result = write()
            if not dry_run and _took_effect(result) and second.active():
                second.replay(kind, lambda: _problem(repeat(DatabaseCuration(second.locations, self._clock))))
            return result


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
            return self._mirrored("entity", False, lambda: entities_store.save(entities, path),
                                  lambda db: db.edit_entities(lambda current: (list(entities), True), "replace the entities"))
        self._database().edit_entities(lambda current: (list(entities), True), "replace the entities")

    def edit_file(self, edit, what, message, allow_dirty=False, dry_run=False, *, path, git):
        """Apply a pure entity edit to the storage in use."""
        if not self._live():
            return self._mirrored(
                "entity", dry_run,
                lambda: entities_store.edit_file(edit, what, message, allow_dirty, dry_run, path=path, git=git),
                lambda db: db.edit_entities(edit, what))
        return self._database().edit_entities(edit, what, dry_run)


class ConfiguredSubjectFiles(_Configured):
    """`subject_files_port.SubjectFiles` for the storage in use."""

    def edit_file(self, edit, what, message, allow_dirty=False, dry_run=False, *, path, git):
        """Apply a pure subject edit to the storage in use."""
        if not self._live():
            return self._mirrored(
                "subject", dry_run,
                lambda: subjects_store.edit_file(edit, what, message, allow_dirty, dry_run, path=path, git=git),
                lambda db: db.edit_subjects(edit, what))
        return self._database().edit_subjects(edit, what, dry_run)

    def rename(self, edit, old, new, what, message, allow_dirty=False, dry_run=False, *, path, git):
        """`subject_files_port.SubjectMerge`: the files are renamed by `edit`, the database row by row."""
        if self._live():
            return self._database().rename_subject(edit, old, new, what, dry_run)

        def followable(entries):
            renamed, changed = edit(entries)
            where = self._named_without_aliases(old) if changed else None
            if where:
                raise subjects_store.SubjectsError(
                    f"{where} names {old!r}, and the build does not follow an alias there, so it would fail; rename "
                    "it once the database is the source of truth, or change that input first")
            return renamed, changed
        return self._mirrored(
            "subject", dry_run,
            lambda: subjects_store.edit_file(followable, what, message, allow_dirty, dry_run, path=path, git=git),
            lambda db: db.rename_subject(edit, old, new, what))

    def _named_without_aliases(self, name):
        """The input that names `name` and is read before the aliases are loaded, or None. Only general_facts.json
        is read after them."""
        for filename in fact_ingest_decisions.FACT_FILENAMES:
            path = local_buildfiles.join(self._locations.data_dir, filename)
            if local_buildfiles.exists(path) and name in add_fact_store.file_subjects(path):
                return filename
        if entity_queries_store.has_imported_rows(self._locations.db_path, name):
            return "an imported table"
        return None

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
            def take_the_files_entities(db):
                entities = entity_repository_store.read_file(self._locations.entities_file(data_dir))
                return db.edit_entities(lambda current: (list(entities or []), True), "migrate keywords")
            return self._mirrored(
                "entity", dry_run,
                lambda: entity_migration_store.migrate_keywords(allow_dirty, dry_run, keep_keywords, git=git,
                                                                data_dir=data_dir),
                take_the_files_entities)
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
