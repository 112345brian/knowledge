"""Adapters of snapshots and of the in-place table restore: SQLite's online backup API and one transaction.

Infrastructure ring (tach layer `infrastructure`): implements `snapshot_port`. A snapshot is taken with
`Connection.backup` (a consistent copy even while another connection writes, unlike copying the file), written to a
temporary name in the destination directory, checked with `PRAGMA integrity_check`, and only then linked under its
final name, which fails if that name exists: a half-written or overwritten snapshot cannot happen.
"""

__arbor__ = {"ring": "infrastructure"}

import os
import sqlite3
import tempfile
from typing import Any, List, Mapping, Optional, Sequence, Tuple

from knowledge.database import audit_rules
from knowledge.database import live_schema_store
from knowledge.database.migration_rules import MigrationError
from knowledge.database import snapshot_rules
from knowledge.database.export_store import readonly_uri
from knowledge.database.snapshot_rules import SnapshotError


# what a command meets when the database it reads is damaged or absent; the CLI answers it without a traceback
DATABASE_ERROR = sqlite3.DatabaseError
_UNREADABLE = {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_NOTADB}


def database_empty(path):
    """Whether the file at `path` is there with nothing in it: SQLite opens it, and finds no tables."""
    return os.path.isfile(path) and os.path.getsize(path) == 0


def database_unreadable(error):
    """Whether the file itself cannot be read; a lock, a constraint or a bad statement is not that."""
    return (getattr(error, "sqlite_errorcode", None) or 0) & 0xFF in _UNREADABLE

def _problems(con: sqlite3.Connection) -> List[str]:
    return [r[0] for r in con.execute("PRAGMA integrity_check") if r[0] != "ok"]


def _open_readonly(path: str) -> sqlite3.Connection:
    if not os.path.isfile(path):
        raise SnapshotError(f"there is no database at {path}")
    return sqlite3.connect(readonly_uri(path), uri=True)


def _backup_exclusive(source: str, dest: str) -> None:
    """Copy the database `source` to `dest` through the backup API, verified, atomically and never over an existing file."""
    if os.path.exists(dest):
        raise FileExistsError(f"{dest} already exists")
    src = _open_readonly(source)                   # first: a missing source must leave nothing behind
    tmp = ""
    try:
        directory = os.path.dirname(dest) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".snapshot-partial-")
        os.close(fd)
        out = sqlite3.connect(tmp)
        try:
            src.backup(out)
            problems = _problems(out)
        except sqlite3.Error as e:
            raise SnapshotError(f"cannot copy {source}: {e}") from e
        finally:
            out.close()
        if problems:
            raise SnapshotError("the copy failed its integrity check: " + "; ".join(problems))
        try:
            os.link(tmp, dest)                     # fails if `dest` appeared meanwhile: never overwrites
        except FileExistsError:
            raise
        except OSError:                            # a file system without hard links: a checked rename instead
            if os.path.exists(dest):
                raise FileExistsError(f"{dest} already exists")
            os.rename(tmp, dest)
    finally:
        src.close()
        if tmp and os.path.exists(tmp):
            os.remove(tmp)


class SqliteSnapshots:
    """`Snapshots` for one live database and one snapshot directory."""

    def __init__(self, db_path: str, directory: str):
        self.db_path = db_path
        self.directory = directory

    def create(self, name: str) -> str:
        """Take a verified consistent copy of the live database as `name` in the directory; never over an existing file."""
        dest = os.path.join(self.directory, name)
        _backup_exclusive(self.db_path, dest)
        return dest

    def names(self) -> List[str]:
        """Every file name in the snapshot directory (none when it does not exist)."""
        return sorted(os.listdir(self.directory)) if os.path.isdir(self.directory) else []

    def remove(self, name: str) -> None:
        """Delete snapshot `name`."""
        os.remove(os.path.join(self.directory, name))

    def check(self, path: str) -> Tuple[int, List[str]]:
        """(schema version, integrity problems) of the database file at `path`."""
        con = _open_readonly(path)
        try:
            return con.execute("PRAGMA user_version").fetchone()[0], _problems(con)
        except sqlite3.DatabaseError as e:
            return 0, [str(e)]
        finally:
            con.close()

    def copy_new(self, source: str, dest: str) -> None:
        """Copy the verified database `source` to the new file `dest`; FileExistsError if `dest` exists."""
        _backup_exclusive(source, dest)


class SqliteSchemaMigrations:
    """`SchemaMigrations` over one database file."""

    def __init__(self, db_path: str):
        self.db_path = db_path

    def _connect(self) -> sqlite3.Connection:
        if not os.path.isfile(self.db_path):
            raise MigrationError(f"there is no database at {self.db_path}")
        con = sqlite3.connect(self.db_path, isolation_level=None)      # autocommit: BEGIN/COMMIT are explicit
        con.execute("PRAGMA foreign_keys = OFF")       # SQLite's table-rebuild procedure; checked before commit
        return con

    def _pragma(self, name: str) -> int:
        con = self._connect()
        try:
            return con.execute(f"PRAGMA {name}").fetchone()[0]
        finally:
            con.close()

    def application_id(self) -> int:
        """`PRAGMA application_id`."""
        return self._pragma("application_id")

    def user_version(self) -> int:
        """The schema version of the database."""
        return self._pragma("user_version")

    def apply(self, version: int, statements: Sequence[str]) -> None:
        """Run `statements` and set the schema version, all or nothing."""
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            broken = set(con.execute("PRAGMA foreign_key_check").fetchall())
            for statement in statements:
                con.execute(statement)
            if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'audit_log'").fetchone():
                for statement in live_schema_store.trigger_statements(con):
                    con.execute(statement)
            introduced = set(con.execute("PRAGMA foreign_key_check").fetchall()) - broken
            if introduced:
                tables = ", ".join(sorted({row[0] for row in introduced}))
                raise MigrationError(f"migration to schema version {version} broke foreign keys in {tables}")
            con.execute(f"PRAGMA user_version = {int(version)}")
            con.execute("COMMIT")
        except sqlite3.Error as e:
            raise MigrationError(f"migration to schema version {version} failed: {e}") from e
        finally:
            con.close()                                 # an open transaction is rolled back


class _Staged:
    """A replacement applied inside an open transaction (see `SqliteTableRestore.stage`)."""

    def __init__(self, con: sqlite3.Connection, introduced: List[str]):
        self._con: Optional[sqlite3.Connection] = con
        self._introduced = introduced

    def new_violations(self) -> List[str]:
        """The foreign-key problems the replacement introduced."""
        return self._introduced

    def _end(self, sql: str) -> None:
        if self._con is None:
            return
        try:
            if self._con.in_transaction:
                self._con.execute(sql)
        finally:
            self._con.close()
            self._con = None

    def apply(self) -> None:
        """Clear the audit context and commit."""
        if self._con is not None and self._con.execute("SELECT 1 FROM sqlite_master WHERE name = 'audit_context'").fetchone():
            self._con.execute("DELETE FROM audit_context")
        self._end("COMMIT")

    def discard(self) -> None:
        """Roll the transaction back."""
        self._end("ROLLBACK")


class SqliteTableRestore:
    """`TableRestore` over one database file. Foreign keys are off for the connection (a restored table may point at a
    row that is replaced a moment later); `stage` compares the foreign-key problems before and after instead. The audit
    context (when the database has one) names the restore, so its row changes are attributed to it."""

    def __init__(self, db_path: str):
        self.db_path = db_path

    def _connect(self) -> sqlite3.Connection:
        if not os.path.isfile(self.db_path):
            raise SnapshotError(f"there is no database at {self.db_path}")
        con = sqlite3.connect(self.db_path, isolation_level=None)      # autocommit: BEGIN/COMMIT are explicit
        con.execute("PRAGMA foreign_keys = OFF")
        return con

    def user_version(self) -> int:
        """The schema version of the database."""
        con = self._connect()
        try:
            return con.execute("PRAGMA user_version").fetchone()[0]
        finally:
            con.close()

    def tables(self) -> List[str]:
        """The tables that exist."""
        con = self._connect()
        try:
            return [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        finally:
            con.close()

    @staticmethod
    def _violations(con: sqlite3.Connection) -> List[str]:
        return [f"{r[0]} row {r[1]} -> {r[2]}" for r in con.execute("PRAGMA foreign_key_check")]

    @staticmethod
    def _replace(con: sqlite3.Connection, table: str, rows: Sequence[Mapping[str, Any]]) -> None:
        name = audit_rules.ident(table)
        known = {r[1] for r in con.execute(f"PRAGMA table_info({name})")}
        for row in rows:
            extra = set(row) - known
            if extra:
                raise SnapshotError(f"{table}: the source has column(s) this database lacks: {', '.join(sorted(extra))}")
        con.execute(f"DELETE FROM {audit_rules.quote_ident(table)}")
        for row in rows:
            cols = list(row)
            con.execute(f"INSERT INTO {audit_rules.quote_ident(table)} ({', '.join(map(audit_rules.quote_ident, cols))}) "
                        f"VALUES ({', '.join('?' for _ in cols)})", [row[c] for c in cols])

    def stage(self, via: str, replacements: Mapping[str, Sequence[Mapping[str, Any]]]) -> _Staged:
        """Replace the named tables inside one immediate transaction and return it, still open, for the caller to apply or
        discard. A failure rolls everything back before it propagates."""
        con = self._connect()
        try:
            has_context = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'audit_context'").fetchone()
            con.execute("BEGIN IMMEDIATE")
            if has_context:
                con.execute("INSERT OR REPLACE INTO audit_context (id, via, session_id, at) VALUES (1, ?, NULL, NULL)", (via,))
            before = self._violations(con)
            for table, rows in replacements.items():
                self._replace(con, table, rows)
            return _Staged(con, snapshot_rules.new_violations(before, self._violations(con)))
        except BaseException as e:
            if con.in_transaction:
                con.execute("ROLLBACK")
            con.close()
            if isinstance(e, sqlite3.Error):          # a row the database refuses: nothing changed, say so plainly
                raise SnapshotError(f"restoring failed and nothing was changed: {e}") from e
            raise
