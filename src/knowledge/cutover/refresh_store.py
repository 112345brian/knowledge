"""SQLite adapter of the refresh ports: the live database and a scratch build side by side. It moves rows and decides
nothing (`refresh_rules` does)."""

__arbor__ = {"ring": "infrastructure"}

import contextlib
import sqlite3

from knowledge.database import live_schema_store
from knowledge.entities import privacy_store
from knowledge.cutover.refresh_rules import RefreshError


def _rows(con, table, with_rowid):
    select = "rowid AS _rowid, *" if with_rowid else "*"
    cur = con.execute(f'SELECT {select} FROM "{table}"')
    names = [d[0] for d in cur.description]
    return [dict(zip(names, row)) for row in cur.fetchall()]


class _Session:
    def __init__(self, live, scratch):
        self._live, self._scratch = live, scratch

    def tables(self):
        query = "SELECT name FROM sqlite_master WHERE type = 'table'"
        return sorted({r[0] for r in self._live.execute(query)} & {r[0] for r in self._scratch.execute(query)})

    def versions(self):
        return tuple(con.execute("PRAGMA user_version").fetchone()[0] for con in (self._live, self._scratch))

    def live_rows(self, table):
        return _rows(self._live, table, True)

    def scratch_rows(self, table):
        return _rows(self._scratch, table, False)

    def aliases(self, spec_aliases):
        table, alias, key = spec_aliases.split(".")
        return dict(self._live.execute(f'SELECT "{alias}", "{key}" FROM "{table}"'))

    def insert(self, table, row):
        values = {k: v for k, v in row.items() if k != "id"}
        columns = ", ".join(f'"{c}"' for c in values)
        return self._live.execute(f'INSERT INTO "{table}" ({columns}) VALUES ({", ".join("?" * len(values))})',
                                  list(values.values())).lastrowid

    def update(self, table, rowid, changes):
        assignments = ", ".join(f'"{c}" = ?' for c in changes)
        self._live.execute(f'UPDATE "{table}" SET {assignments} WHERE rowid = ?', [*changes.values(), rowid])

    def delete(self, table, rowid):
        self._live.execute(f'DELETE FROM "{table}" WHERE rowid = ?', (rowid,))

    def derive(self, statement):
        self._live.execute(statement)

    def apply_privacy(self, rules):
        repository = privacy_store.SqlitePrivacyRepository(self._live)
        outcome = repository.apply_rules(rules)
        repository.raise_history_of_private_facts()
        return len(outcome.raised)

    def broken_references(self):
        return len(self._live.execute("PRAGMA foreign_key_check").fetchall())


class SqliteRefreshStore:
    def __init__(self, db_path):
        self._path = db_path

    def application_id(self):
        con = sqlite3.connect(f"file:{self._path}?mode=ro", uri=True)
        try:
            return con.execute("PRAGMA application_id").fetchone()[0]
        finally:
            con.close()

    @contextlib.contextmanager
    def session(self, scratch_path):
        live = sqlite3.connect(self._path, isolation_level=None, timeout=30)
        scratch = sqlite3.connect(f"file:{scratch_path}?mode=ro", uri=True)
        try:
            live.execute("PRAGMA foreign_keys = ON")
            live.execute("BEGIN IMMEDIATE")
            try:
                with live_schema_store.writing_as(live, "refresh"):
                    yield _Session(live, scratch)
                live.execute("COMMIT")
            except BaseException as e:
                live.execute("ROLLBACK")
                if isinstance(e, sqlite3.IntegrityError):      # a row the schema will not take: say so, change nothing
                    raise RefreshError(f"the merge would break the database ({e}); nothing was changed") from e
                raise
        finally:
            live.close()
            scratch.close()
