"""The CLI answers an unreadable database with a message; every other database error keeps its traceback. A curation
change forgets its audit writer before it commits, so nothing can fail after the change is saved."""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from knowledge.database import migration_rules
from knowledge.curation import curation_store  # noqa: E402
from knowledge.app import cli_main as knowledge  # noqa: E402
from knowledge.database import live_schema_store  # noqa: E402


def _raising(monkeypatch, run):
    def app(**kwargs):
        run()
    monkeypatch.setattr(knowledge, "app", app)


@pytest.mark.parametrize("content", [None, b"not a database at all, not even close" * 10])
def test_a_missing_or_damaged_database_is_a_message(tmp_path, monkeypatch, capsys, content):
    path = tmp_path / "k.db"
    if content:
        path.write_bytes(content)

    def read():
        sqlite3.connect(f"file:{path}?mode=ro", uri=True).execute("SELECT * FROM sqlite_master").fetchall()
    _raising(monkeypatch, read)
    assert knowledge.main([]) == 1
    assert "cannot be read" in capsys.readouterr().err


@pytest.mark.parametrize("sql", ["INSERT INTO t VALUES (1)", "SELECT * FROM missing", "locked"])
def test_any_other_database_error_is_not_dressed_up_as_damage(tmp_path, monkeypatch, sql):
    path = str(tmp_path / "k.db")
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("CREATE TABLE t (n INTEGER UNIQUE)")
    holder.execute("INSERT INTO t VALUES (1)")
    if sql == "locked":
        holder.execute("BEGIN EXCLUSIVE")
    _raising(monkeypatch, lambda: sqlite3.connect(path, timeout=0).execute(
        "SELECT * FROM t" if sql == "locked" else sql))
    with pytest.raises(sqlite3.Error):
        knowledge.main([])
    holder.close()


def test_a_curation_change_leaves_nothing_to_do_after_its_commit(tmp_path):
    path = str(tmp_path / "k.db")
    con = sqlite3.connect(path)
    live_schema_store.install(con)
    con.execute(f"PRAGMA application_id = {migration_rules.LIVE_APPLICATION_ID}")
    con.commit()
    con.close()
    statements = []
    with curation_store.SqliteCurationStore(path).session() as session:
        session.unit_of_work._con.set_trace_callback(statements.append)
        session.unit_of_work.commit()
    assert [s.split()[0] for s in statements] == ["DELETE", "COMMIT"]
    with sqlite3.connect(path) as after:
        assert after.execute("SELECT COUNT(*) FROM audit_context").fetchone() == (0,)
