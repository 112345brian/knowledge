"""Schema migrations of a migrated (source of truth) database: numbered steps, a snapshot first, all or nothing."""

import codebase
import glob
import os
import re
import sqlite3

import pytest

from knowledge.database import migration_rules
from knowledge.base import clock
from knowledge.app import db_snapshot
from knowledge.database import migration_rules as rules

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE = os.path.join(REPO, "src", "knowledge")
BASELINE = os.path.join(REPO, "tests", "golden", f"schema_v{rules.OLDEST_SUPPORTED}.sql")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def make_db(path, version=rules.OLDEST_SUPPORTED, marked=True, script="CREATE TABLE t (id INTEGER PRIMARY KEY, x TEXT);"):
    con = sqlite3.connect(path)
    con.executescript(script)
    con.execute(f"PRAGMA user_version = {version}")
    if marked:
        con.execute(f"PRAGMA application_id = {migration_rules.LIVE_APPLICATION_ID}")
    con.commit()
    con.close()


def schema_of(path):
    con = sqlite3.connect(path)
    rows = con.execute("SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type, name").fetchall()
    con.close()
    return [(t, n, re.sub(r"\s+", " ", re.sub(r"--[^\n]*", "", s)).strip()) for t, n, s in rows]


def migrate(tmp_path, steps):
    path = str(tmp_path / "k.db")
    api = db_snapshot.compose_migrations(path, str(tmp_path / "snaps"), clock.from_environment(), steps)
    return api.migrate_database()


def version_of(path):
    con = sqlite3.connect(path)
    try:
        return con.execute("PRAGMA user_version").fetchone()[0]
    finally:
        con.close()


BASE = rules.OLDEST_SUPPORTED


def test_the_oldest_supported_schema_migrates_to_todays_schema(tmp_path):
    """Changing schema.sql or a client .sql file without a migration step fails here."""
    old, new = str(tmp_path / "old.db"), str(tmp_path / "new.db")
    make_db(old, script=read(BASELINE))
    con = sqlite3.connect(new)
    client_sql = sorted(glob.glob(os.path.join(codebase.CLIENT_ROOT, "*.sql")))
    assert client_sql, "no client schema files found"
    for script in [os.path.join(CODE, "schema.sql")] + client_sql:
        con.executescript(read(script))
    current = con.execute("PRAGMA user_version").fetchone()[0]
    con.close()
    assert rules.target_version() == current
    db_snapshot.compose_migrations(old, str(tmp_path / "snaps"), clock.from_environment()).migrate_database()
    assert schema_of(old) == schema_of(new)
    assert version_of(old) == current


def test_steps_apply_in_order_after_a_snapshot(tmp_path):
    path = str(tmp_path / "k.db")
    make_db(path)
    steps = {BASE + 1: ("ALTER TABLE t ADD COLUMN y TEXT",), BASE + 2: ("UPDATE t SET y = 'z'", "CREATE TABLE u (a)")}
    result = migrate(tmp_path, steps)
    assert (result.before, result.after) == (BASE, BASE + 2) and version_of(path) == BASE + 2
    assert version_of(result.snapshot) == BASE


def test_nothing_to_do_takes_no_snapshot(tmp_path):
    make_db(str(tmp_path / "k.db"))
    result = migrate(tmp_path, {})
    assert (result.before, result.after, result.snapshot) == (BASE, BASE, "")
    assert not os.path.exists(tmp_path / "snaps")


@pytest.mark.parametrize("bad", ["CREATE TABLE t (x)", "DELETE FROM parent"])
def test_a_failing_step_changes_nothing(tmp_path, bad):
    path = str(tmp_path / "k.db")
    make_db(path, script="CREATE TABLE t (id INTEGER PRIMARY KEY, x TEXT);"
                         "CREATE TABLE parent (id INTEGER PRIMARY KEY); CREATE TABLE child (p REFERENCES parent(id));"
                         "INSERT INTO parent VALUES (1); INSERT INTO child VALUES (1);")
    before = schema_of(path)
    with pytest.raises(rules.MigrationError):
        migrate(tmp_path, {BASE + 1: ("CREATE TABLE u (a)",), BASE + 2: (bad,)})
    assert version_of(path) == BASE + 1                       # the first step is complete, the failed one left nothing
    assert [n for _, n, _ in schema_of(path)] == sorted([n for _, n, _ in before] + ["u"])
    con = sqlite3.connect(path)
    assert con.execute("SELECT COUNT(*) FROM parent").fetchone()[0] == 1
    con.close()


@pytest.mark.parametrize("kwargs,words", [
    (dict(marked=False), "built from files"),
    (dict(version=BASE - 1), "older"),
    (dict(version=BASE + 9), "newer"),
])
def test_databases_that_may_not_be_migrated(tmp_path, kwargs, words):
    make_db(str(tmp_path / "k.db"), **kwargs)
    with pytest.raises(rules.MigrationError, match=words):
        migrate(tmp_path, {BASE + 1: ("CREATE TABLE u (a)",)})
    assert not os.path.exists(tmp_path / "snaps")


def test_a_gap_in_the_steps_is_refused(tmp_path):
    make_db(str(tmp_path / "k.db"))
    with pytest.raises(rules.MigrationError, match="no migration"):
        migrate(tmp_path, {BASE + 2: ("CREATE TABLE u (a)",)})


def test_a_missing_database_is_refused_and_not_created(tmp_path):
    with pytest.raises(rules.MigrationError, match="no database"):
        migrate(tmp_path, {})
    assert not os.path.exists(tmp_path / "k.db")


def test_a_version_5_database_gains_subjects_listed_as_not_listed(tmp_path):
    """Nothing recorded it before; the next refresh sets it from subjects.json."""
    path = str(tmp_path / "k.db")
    make_db(path, script=read(BASELINE))
    steps = {5: rules.MIGRATIONS[5]}
    migrate(tmp_path, steps)
    con = sqlite3.connect(path)
    con.execute("INSERT INTO subjects (name) VALUES ('old')")
    con.commit()
    con.close()
    assert migrate(tmp_path, rules.MIGRATIONS).before == 5
    con = sqlite3.connect(path)
    assert con.execute("SELECT listed FROM subjects WHERE name = 'old'").fetchone() == (0,)
    con.close()
