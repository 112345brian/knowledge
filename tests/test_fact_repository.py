"""`fact_repository_port.FactRepository`: the same loading and saving of a fact, whether the files hold it or the
database does."""
import json
import os
import sqlite3

import pytest

from knowledge.database import migration_rules
from knowledge.facts import fact_repository_store as store
from knowledge.facts.fact_repository_port import Fetched, History
from knowledge.entities import privacy_store
from appctx import fixed_clock
from test_fact_revisions import world, entry, T1, T2  # noqa: F401  (world is a fixture)

SEED = [entry("a", statement="A.", date_added="2026-09-01"), entry("b", statement="B.", date_added="2026-09-01")]


def rules_file(world):
    return os.path.join(world.env.data_dir, "privacy_rules.json")


def files_repository(world, tmp_path):
    return store.FileFactRepository(world.env.data_dir)


def database_repository(world, tmp_path):
    built, path = world.build(), str(tmp_path / "live.db")
    file = sqlite3.connect(path)
    built.backup(file)
    file.execute(f"PRAGMA application_id = {migration_rules.LIVE_APPLICATION_ID}")
    file.commit()
    file.close()
    return store.SqliteFactRepository(path, privacy_store, rules_file(world))


@pytest.fixture(params=[files_repository, database_repository], ids=["files", "database"])
def repo(request, world, tmp_path):
    world.seed(general=SEED)
    return request.param(world, tmp_path)


def revise(repo, key, changes, at=T1, **kw):
    change = repo.begin(publish=False).change
    return change.append_revision(key, changes, "because", "cli", clock=fixed_clock(at), **kw)


def test_load_save_and_history(repo):
    assert repo.get("a").fact["statement"] == "A." and repo.get("a").fact["revision"] == 1
    assert repo.get("nope") == Fetched(True) and repo.history("nope") == History(True)
    result = revise(repo, "a", {"statement": "  New.  "})
    assert result.ok, result.errors
    assert result.revision == repo.get("a").fact and repo.get("a").fact["statement"] == "New."
    assert [r["revision"] for r in repo.history("a").revisions] == [1, 2]


def test_refusals_write_nothing(repo):
    assert revise(repo, "b", {"status": "superseded", "superseded_by": "a"}, at=T1).ok
    for key, changes, kw, word in [
            ("nope", {"notes": "x"}, {}, "unknown source_key"),
            ("a", {"statement": "A."}, {}, "no field would change"),
            ("a", {"status": "pending"}, {}, "cannot become"),
            ("a", {"status": "superseded", "superseded_by": "b"}, {}, "superseded"),
            ("a", {"notes": "x"}, {"expect": {"status": "retracted"}}, "precondition failed"),
            ("a", {"trust_level": "certain"}, {}, "trust_level"),
            ("a", {"subject": "x"}, {}, "cannot change")]:
        before = repo.history(key).revisions
        result = revise(repo, key, changes, at=T2, **kw)
        assert not result.ok and word in result.errors[0], (changes, result.errors)
        assert repo.history(key).revisions == before


def test_a_private_fact_takes_its_history_private_in_the_database(world, tmp_path):
    world.seed(general=[entry("a", statement="A.", date_added="2026-09-01", visibility="normal")])
    repo = database_repository(world, tmp_path)
    assert revise(repo, "a", {"visibility": "private"}).ok
    assert [r["visibility"] for r in repo.history("a").revisions] == ["private", "private"]
    con = sqlite3.connect(repo.path)
    assert con.execute("SELECT visibility FROM facts WHERE source_key = 'a'").fetchone() == ("private",)


def test_the_database_row_follows_and_search_finds_it(world, tmp_path):
    world.seed(general=SEED)
    repo = database_repository(world, tmp_path)
    assert revise(repo, "a", {"statement": "Zebra."}).ok
    assert revise(repo, "b", {"status": "superseded", "superseded_by": "a"}, at=T2).ok
    con = sqlite3.connect(repo.path)
    ids = dict(con.execute("SELECT source_key, id FROM facts"))
    assert con.execute("SELECT superseded_by_fact_id, status FROM facts WHERE source_key = 'b'").fetchone() == (ids["a"], "superseded")
    assert con.execute("SELECT rowid FROM facts_fts WHERE facts_fts MATCH 'zebra'").fetchall() == [(ids["a"],)]


def test_a_database_built_from_files_is_never_written(world, tmp_path):
    world.seed(general=SEED)
    repo = database_repository(world, tmp_path)
    con = sqlite3.connect(repo.path)
    con.execute("PRAGMA application_id = 0")
    con.close()
    result = revise(repo, "a", {"notes": "x"})
    assert not result.ok and "built from files" in result.errors[0]
    assert len(repo.history("a").revisions) == 1


@pytest.mark.parametrize("storage", [files_repository, database_repository], ids=["files", "database"])
def test_the_privacy_rules_apply_to_what_is_saved_and_a_bad_rules_file_saves_nothing(world, tmp_path, storage):
    world.seed(general=[entry("a", statement="A.", date_added="2026-09-01", visibility="normal")])
    repo = storage(world, tmp_path)
    with open(rules_file(world), "w") as f:
        json.dump({"version": 1, "keywords": ["zebra"]}, f)
    result = revise(repo, "a", {"statement": "My zebra."})
    assert result.ok and result.revision == repo.get("a").fact and result.revision["visibility"] == "private"
    with open(rules_file(world), "w") as f:
        f.write("{not json")
    assert not revise(repo, "a", {"notes": "x"}, at=T2).ok
    assert len(repo.history("a").revisions) == 2


def test_get_and_history_answer_with_the_error_instead_of_raising(repo, world):
    broken = repo.path if hasattr(repo, "path") else os.path.join(world.env.data_dir, "general_facts.json")
    with open(broken, "wb") as f:
        f.write(b"not a database, not json " * 100)
    assert not repo.get("a").ok and repo.get("a").errors
    assert not repo.history("a").ok and repo.history("a").errors
