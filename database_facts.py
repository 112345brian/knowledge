"""Composition root for the facts of the database that is the source of truth: binds database_revision_service to the
SQLite adapters. Composition root (tach layer `composition`). The only place the bare database adapter is constructed (a test checks)."""

__arbor__ = {"ring": "composition"}

import database_revision_service
import fact_ingest
import fact_ingest_decisions
import entity_repository_store
import fact_repository_store
import local_buildfiles
import local_inputs
import local_stores
import locks
import privacy_store
import wiring
from types import SimpleNamespace
from database_revision_service import DatabaseRevisionDeps
from normal_outputs import NormalOutputs
from locations import FACTS_FILENAME


class _Stores:
    """The build's SQLite stores, except that committing is the repository's to do, and the privacy rules are read
    from this data directory's file."""

    def __getattr__(self, name):
        return getattr(local_stores, name)

    def unit_of_work(self, con):
        return SimpleNamespace(commit=lambda: None)


def _ingest(locations):
    """`ingest(con, entry)` for the database adapter: one new entry inserted by the build's own fact ingest."""
    context = SimpleNamespace(stores=_Stores(), inputs=local_inputs, locations=locations)

    def ingest(con, entry):
        entries = fact_ingest_decisions.entry_refs([entry], FACTS_FILENAME)
        report = fact_ingest.compose(context, con).ingest_entries(con, entries, fact_ingest_decisions.GENERAL_FACTS)
        if report.unknown_citekeys:
            return f"--source-citekey {sorted(report.unknown_citekeys)[0]!r} not found in sources table"
        return None if report.ingested else "the entry is not one the database can hold"
    return ingest


def compose(locations, db_path=None, db_dir=None, files=local_buildfiles):
    """A `FactRepository` over the live database (`locations`' own unless `db_path` and `db_dir` name another)."""
    path, directory = db_path or locations.db_path, db_dir or locations.db_dir
    deps = wiring.verify(DatabaseRevisionDeps(
        repository=fact_repository_store.SqliteFactRepository(path, privacy_store, locations.privacy_rules(),
                                                             _ingest(locations)),
        entity_links=entity_repository_store.SqliteFactLinks(path),
        outputs=NormalOutputs(files, locations)))
    return database_revision_service.PublishedFactRepository(
        deps, path, directory, lambda: locks.file_lock(locks.lock_path(path)))
