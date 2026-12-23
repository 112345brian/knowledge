"""SQLite adapter of the curation ports over the database that is the source of truth. It moves rows and decides
nothing (`database_curation_service` does).
Infrastructure ring (tach layer `infrastructure`)."""

__arbor__ = {"ring": "infrastructure"}

import contextlib
import sqlite3

from knowledge.database import migration_rules
from knowledge.database import live_schema_store
from knowledge.entities import entity_repository_store
from knowledge.entities import privacy_store
from knowledge.subjects import subject_repository_store
from knowledge.subjects.subject_files_port import AliasRejected
from knowledge.curation.curation_port import CurationError

class _UnitOfWork:
    def __init__(self, con, forget):
        self._con, self._forget = con, forget

    def commit(self):
        self._forget()                  # before the commit: nothing may fail once the change is saved
        self._con.execute("COMMIT")


class _Session:
    def __init__(self, con, forget):
        self._con = con
        self.unit_of_work = _UnitOfWork(con, forget)

    def entities(self):
        return entity_repository_store.read_entities(self._con)

    def replace_entities(self, entities):
        entity_repository_store.replace_entities(self._con, entities)

    def fact_texts(self):
        return entity_repository_store.SqliteEntityRepository(self._con).fact_texts()

    def replace_links(self, fact_id, entity_keys):
        entity_repository_store.write_links(self._con, fact_id, entity_keys)

    def subject_entries(self):
        return subject_repository_store.read_entries(self._con)

    def write_subject(self, entry):
        subject_repository_store.write_entry(self._con, entry)

    def rename_subject(self, old, new):
        subject_repository_store.rename(self._con, old, new)

    def subject_parents(self):
        return subject_repository_store.read_parents(self._con)

    def deprecated_subjects(self):
        return subject_repository_store.read_deprecated(self._con)

    def merge_subjects(self, old, into, into_parent):
        ids = tuple(subject_repository_store.subject_id(self._con, name) for name in (into, old))
        moved = self._con.execute("UPDATE facts SET subject_id = ? WHERE subject_id = ?", ids).rowcount
        if self._con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'measurements'").fetchone():
            self._con.execute("UPDATE measurements SET subject_id = ? WHERE subject_id = ?", ids)
        subject_repository_store.merge_rows(self._con, old, into, into_parent)
        return moved

    def apply_privacy(self, rules):
        repository = privacy_store.SqlitePrivacyRepository(self._con)
        outcome = repository.apply_rules(rules)
        repository.raise_history_of_private_facts()
        return len(outcome.raised)


class SqliteCurationStore:
    """`curation_port.CurationStore` over the database at a path."""
    def __init__(self, db_path):
        self._path = db_path

    @contextlib.contextmanager
    def session(self):
        """One write transaction, refused unless the database is marked as the source of truth."""
        try:
            con = sqlite3.connect(f"file:{self._path}?mode=rw", uri=True, isolation_level=None, timeout=30)
            try:
                con.execute("PRAGMA foreign_keys = ON")
                con.execute("BEGIN IMMEDIATE")          # closing without COMMIT undoes everything
                if con.execute("PRAGMA application_id").fetchone()[0] != migration_rules.LIVE_APPLICATION_ID:
                    raise CurationError("this database is built from files; change the files instead")
                with live_schema_store.writing_as(con, "curation") as forget:
                    yield _Session(con, forget)
            finally:
                con.close()
        except (sqlite3.Error, AliasRejected) as e:
            raise CurationError(f"{self._path} did not take the change ({e}); nothing was changed") from e
