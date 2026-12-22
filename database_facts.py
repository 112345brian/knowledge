"""Composition root for the facts of the database that is the source of truth: binds database_revision_service to the
SQLite adapters. Composition root (tach layer `composition`). The only place the bare database adapter is constructed (a test checks)."""

__arbor__ = {"ring": "composition"}

import database_revision_service
import entity_repository_store
import fact_repository_store
import local_buildfiles
import locks
import privacy_store
import wiring
from database_revision_service import DatabaseRevisionDeps
from normal_outputs import NormalOutputs


def compose(locations, db_path=None, db_dir=None, files=local_buildfiles):
    """A `FactRepository` over the live database (`locations`' own unless `db_path` and `db_dir` name another)."""
    path, directory = db_path or locations.db_path, db_dir or locations.db_dir
    deps = wiring.verify(DatabaseRevisionDeps(
        repository=fact_repository_store.SqliteFactRepository(path, privacy_store, locations.privacy_rules()),
        entity_links=entity_repository_store.SqliteFactLinks(path),
        outputs=NormalOutputs(files, locations)))
    return database_revision_service.PublishedFactRepository(
        deps, path, directory, lambda: locks.file_lock(locks.lock_path(path)))
