"""Composition root (tach layer `composition`) for database snapshots and the in-place restore of chosen tables.

Binds `migration_service`, `snapshot_service` and `restore_tables_service` to the SQLite adapters: `compose_snapshots` for taking, listing
and restoring snapshots of a database, `compose_restore_tables` for replacing chosen tables of a database from a
snapshot file or an export folder.
"""

__arbor__ = {"ring": "composition"}

import functools

from knowledge.database import migration_rules
from knowledge.database import migration_service
from knowledge.database import restore_tables_service
from knowledge.database import snapshot_service
from knowledge.database.export_store import DirExportFiles, SqliteExportReads
from knowledge.database.migration_service import MigrationDeps
from knowledge.database.restore_tables_service import RestoreTablesDeps
from knowledge.database.snapshot_service import SnapshotDeps
from knowledge.database.snapshot_store import SqliteSchemaMigrations, SqliteSnapshots, SqliteTableRestore
from knowledge.app.wiring import bind_all

SNAPSHOT_API = ("take_snapshot", "list_snapshots", "restore_snapshot")
RESTORE_TABLES_API = ("restore_tables_from_snapshot", "restore_tables_from_export")
MIGRATION_API = ("migrate_database",)


def compose_snapshots(db_path, directory, clock):
    """Snapshot use cases for the database at `db_path`, with snapshots kept in `directory`."""
    return bind_all(snapshot_service, SnapshotDeps(SqliteSnapshots(db_path, directory), clock), SNAPSHOT_API)


def compose_migrations(db_path, snapshot_dir, clock, steps=migration_rules.MIGRATIONS):
    """Schema migration of the database at `db_path`, snapshotting into `snapshot_dir` first."""
    api = bind_all(migration_service, MigrationDeps(
        SqliteSchemaMigrations(db_path), SqliteSnapshots(db_path, snapshot_dir), clock), MIGRATION_API)
    api.migrate_database = functools.partial(api.migrate_database, steps=steps)
    return api


def compose_restore_tables(db_path, snapshot_dir, clock, snapshot_source=None, export_dir=None):
    """Table-restore use cases for the database at `db_path`. `snapshot_source` (a database file) and `export_dir` (an
    export folder) are the two places rows can come from; the safety snapshot goes into `snapshot_dir`."""
    return bind_all(restore_tables_service, RestoreTablesDeps(
        SqliteTableRestore(db_path), SqliteSnapshots(db_path, snapshot_dir), SqliteExportReads(snapshot_source or ""),
        DirExportFiles(export_dir or ""), clock), RESTORE_TABLES_API)
