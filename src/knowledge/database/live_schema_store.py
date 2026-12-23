"""Adapter that gives a database the live-only tables and triggers (docs/db-source-of-truth.md, "Logging").

Infrastructure ring (tach layer `infrastructure`): it reads `live.sql` and the real columns of the audited tables,
then builds and runs the trigger SQL from the policy in `audit_rules`. Installing is idempotent, so it can run on every open of the live
database. A rebuild never calls it: the pipeline's schema (schema.sql) is unchanged.

The write use case sets who is writing with `set_context` before its transaction and clears it after; a write
with no context is audited as `via='unknown'`, never skipped.
"""

__arbor__ = {"ring": "infrastructure"}

import contextlib
import json
import os
import sqlite3
from typing import List, Optional, Sequence

from knowledge.database import audit_rules
from knowledge.base import codepaths

LIVE_SQL = os.path.join(codepaths.code_dir(), "live.sql")


_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
_ACTOR = ("COALESCE((SELECT at FROM audit_context WHERE id = 1), " + _NOW + "), "
          "COALESCE((SELECT via FROM audit_context WHERE id = 1), 'unknown'), "
          "(SELECT session_id FROM audit_context WHERE id = 1)")


def _row(prefix: str, columns: Sequence[audit_rules.Column]) -> str:
    return "json_object(" + ", ".join(f"'{audit_rules.ident(c)}', {prefix}.{audit_rules.quote_ident(c)}" for c, _ in columns) + ")"


def _key(prefix: str, columns: Sequence[audit_rules.Column]) -> str:
    return "json_array(" + ", ".join(f"{prefix}.{audit_rules.quote_ident(c)}" for c in audit_rules.key_columns(columns)) + ")"


def audit_trigger_sql(table: str, columns: Sequence[audit_rules.Column]) -> List[str]:
    """The DROP + CREATE statements of the three audit triggers (insert, update, delete) of `table`."""
    t = audit_rules.ident(table)
    out: List[str] = []
    for op, event, old, new, key in (("insert", "INSERT", None, "NEW", "NEW"), ("update", "UPDATE", "OLD", "NEW", "NEW"),
                                     ("delete", "DELETE", "OLD", None, "OLD")):
        name = f"audit_{t}_{op}"
        out.append(f"DROP TRIGGER IF EXISTS {name}")
        out.append(
            f"CREATE TRIGGER {name} AFTER {event} ON {t} BEGIN "
            f"INSERT INTO audit_log (changed_at, via, session_id, table_name, row_key, op, old_json, new_json) "
            f"SELECT {_ACTOR}, '{t}', {_key(key, columns)}, '{op}', "
            f"{_row(old, columns) if old else 'NULL'}, {_row(new, columns) if new else 'NULL'}; END")
    return out


def revisions_guard_sql(columns: Sequence[audit_rules.Column]) -> List[str]:
    """DROP + CREATE of the triggers that make the fact history append-only (see `audit_rules`)."""
    t = audit_rules.ident(audit_rules.REVISIONS_TABLE)
    raisable = audit_rules.ident(audit_rules.RAISABLE_COLUMN)
    others = " AND ".join(f"NEW.{audit_rules.quote_ident(c)} IS OLD.{audit_rules.quote_ident(c)}" for c, _ in columns if c != raisable)
    return [
        f"DROP TRIGGER IF EXISTS {t}_no_delete",
        f"DROP TRIGGER IF EXISTS {t}_update_guard",
        f"CREATE TRIGGER {t}_no_delete BEFORE DELETE ON {t} BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END",
        f"CREATE TRIGGER {t}_update_guard BEFORE UPDATE ON {t} "
        f"WHEN NOT (NEW.{audit_rules.quote_ident(raisable)} = '{audit_rules.RAISED_VALUE}' AND {others}) "
        f"BEGIN SELECT RAISE(ABORT, '{t} is append-only (only {raisable} may be raised to {audit_rules.RAISED_VALUE})'); END",
    ]


def _columns(con: sqlite3.Connection, table: str) -> Optional[List[audit_rules.Column]]:
    """(name, pk position) of `table`, or None when the table does not exist in this database."""
    rows = con.execute(f"PRAGMA table_info({audit_rules.ident(table)})").fetchall()
    return [(r[1], r[5]) for r in rows] or None


def install(con: sqlite3.Connection) -> List[str]:
    """Create the live tables and (re)create the audit and append-only triggers. Returns the names of the triggers
    installed. A curated table that this database lacks is skipped, not an error (a fixture may hold a subset)."""
    with open(LIVE_SQL, encoding="utf-8") as f:
        con.executescript(f.read())
    statements = trigger_statements(con)
    with con:
        for sql in statements:
            con.execute(sql)
    return [s.split()[2] for s in statements if s.startswith("CREATE TRIGGER")]


def make_live(path, mark):
    """Give the freshly built database at `path` the live tables and triggers, and the mark."""
    with contextlib.closing(sqlite3.connect(path)) as con:
        install(con)
        con.execute(f"PRAGMA application_id = {int(mark)}")
        con.commit()


def record_entry(con: sqlite3.Connection, entry) -> None:
    """Keep the entry a fact was added from, inside the caller's transaction. A database without the live tables keeps
    none."""
    if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'added_entries'").fetchone():
        con.execute("INSERT OR REPLACE INTO added_entries (source_key, entry_json) VALUES (?, ?)",
                    (str(entry["source_key"]), json.dumps(entry, ensure_ascii=False)))


def trigger_statements(con: sqlite3.Connection) -> List[str]:
    """The DROP + CREATE statements for the tables this database has now. A schema change must run them again, inside
    its own transaction: rebuilding a table drops the triggers on it."""
    statements: List[str] = []
    for table in audit_rules.AUDITED_TABLES:
        columns = _columns(con, table)
        if columns:
            statements += audit_trigger_sql(table, columns)
    revisions = _columns(con, audit_rules.REVISIONS_TABLE)
    if revisions:
        statements += revisions_guard_sql(revisions)
    return statements


@contextlib.contextmanager
def writing_as(con: sqlite3.Connection, via: str, session_id: Optional[str] = None):
    """Name the writer inside a transaction the caller has already begun, and forget them before it is committed (by
    the caller). Yields `forget()`: a caller that commits inside the block calls it first; otherwise it happens on the
    way out. Commits nothing itself. A database without the live tables audits nothing."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'audit_context'").fetchone():
        yield lambda: None
        return
    con.execute("INSERT OR REPLACE INTO audit_context (id, via, session_id) VALUES (1, ?, ?)", (via, session_id))

    def forget():
        if con.in_transaction:          # after a commit the context is already gone
            con.execute("DELETE FROM audit_context")
    yield forget
    forget()


def set_context(con: sqlite3.Connection, via: str, session_id: Optional[str] = None, at: Optional[str] = None) -> None:
    """Say who is writing (and, optionally, the time the audit rows carry) for the writes that follow."""
    with con:
        con.execute("INSERT OR REPLACE INTO audit_context (id, via, session_id, at) VALUES (1, ?, ?, ?)", (via, session_id, at))


def clear_context(con: sqlite3.Connection) -> None:
    """Forget the actor; later writes are audited as 'unknown' until a context is set again."""
    with con:
        con.execute("DELETE FROM audit_context")
