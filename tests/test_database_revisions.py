"""A revision saved to the database that is the source of truth: entity links follow the new text and
knowledge-normal.db never keeps serving what the fact used to say."""
import ast
import json
import os
import pathlib
import sqlite3

import pytest

import database_facts
import local_buildfiles
import paths
from appctx import fixed_clock
from test_fact_repository import database_repository
from test_fact_revisions import world, entry, REPO, T1, T2  # noqa: F401  (world is a fixture)

SEED = [entry("a", statement="A.", date_added="2026-09-01", visibility="normal"),
        entry("b", statement="B.", date_added="2026-09-01", visibility="normal")]


@pytest.fixture
def published(world, tmp_path):
    """The use case over a live database, with the normal database built next to it."""
    world.seed(general=SEED)
    path = database_repository(world, tmp_path).path
    con = sqlite3.connect(path)
    con.execute("INSERT INTO entities (entity_key, canonical_name, name_norm, type) VALUES ('acme', 'Acme', 'acme', 'organization')")
    con.commit()
    con.close()
    locations = paths.load()
    repo = database_facts.compose(locations, db_path=path, db_dir=str(tmp_path))
    assert revise(repo, "b", {"notes": "first"}).ok                 # builds the normal database
    return repo, path, str(tmp_path / "knowledge-normal.db")


def revise(repo, key, changes, at=T1):
    """One revision through a change, as the services write."""
    change = repo.begin().change
    return change.append_revision(key, changes, "because", "cli", clock=fixed_clock(at))


def query(path, statement):
    con = sqlite3.connect(path)
    try:
        return [r[0] for r in con.execute(statement)]
    finally:
        con.close()


@pytest.mark.parametrize("changes", [{"status": "retracted"}, {"visibility": "private"}])
def test_the_normal_database_stops_serving_what_was_withdrawn(published, changes):
    repo, _, normal = published
    assert "A." in query(normal, "SELECT statement FROM facts")
    assert revise(repo, "a", changes, at=T2).ok
    served = query(normal, "SELECT statement FROM facts WHERE status = 'active'")
    assert "A." not in served and "B." in served


def test_entity_links_follow_the_new_statement(published):
    repo, path, normal = published
    links = "SELECT f.source_key FROM fact_entities fe JOIN facts f ON f.id = fe.fact_id"
    assert revise(repo, "a", {"statement": "Acme makes it."}, at=T2).ok
    assert query(path, links) == ["a"] and query(normal, "SELECT entity_key FROM entities") == ["acme"]
    assert revise(repo, "a", {"statement": "Nobody does."}, at="2026-10-03T10:00:00+00:00").ok
    assert query(path, links) == [] and query(normal, "SELECT entity_key FROM entities") == []


def test_reads_pass_through_and_a_refusal_leaves_the_normal_database_alone(published):
    repo, _, normal = published
    before = os.stat(normal).st_mtime_ns
    assert repo.get("a").fact["statement"] == "A." and len(repo.history("b").revisions) == 2
    assert not revise(repo, "a", {"statement": "A."}, at=T2).ok
    assert os.stat(normal).st_mtime_ns == before


def test_a_normal_database_that_cannot_be_rebuilt_is_removed(published, monkeypatch):
    repo, path, normal = published

    def fail(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr("normal_db_service.build_normal_atomic", fail)
    change = repo.begin().change
    result = change.append_revision("a", {"visibility": "private"}, "because", "cli", clock=fixed_clock(T2))
    published = change.publish("m")
    assert result.ok                                                # saved, and then not published
    assert published.problem.startswith("NOT published: ") and "disk full" in published.problem
    assert published.where == str(repo.path)
    assert not os.path.exists(normal)
    assert repo.get("a").fact["visibility"] == "private"                 # the revision itself is saved


def test_only_the_composition_root_constructs_the_bare_database_adapter():
    """The bare adapter saves without relinking or rebuilding knowledge-normal.db."""
    built = []
    for path in pathlib.Path(REPO).rglob("*.py"):
        if {"tests", ".venv", ".claude", "src"} & set(path.relative_to(REPO).parts):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("fact_repository_store.SqliteFactRepository"):
                built.append(path.name)
            if isinstance(node, ast.ImportFrom) and node.module == "fact_repository_store":
                assert "SqliteFactRepository" not in [a.name for a in node.names], path
    assert built == ["database_facts.py"]


def _count_builds(monkeypatch, error=None):
    import normal_db_service
    built, real = [], normal_db_service.build_normal_atomic

    def build(*args, **kwargs):
        built.append(1)
        if error:
            raise OSError(error)
        return real(*args, **kwargs)
    monkeypatch.setattr("normal_db_service.build_normal_atomic", build)
    return built


def _new(published, key):
    return entry(key, statement=f"Added {key}.", date_added="2026-09-02", visibility="normal")


def test_many_added_facts_rebuild_the_normal_database_once_when_published(published, monkeypatch):
    repo, path, _ = published
    records = [_new(published, "n1"), _new(published, "n2")]
    built, change = _count_builds(monkeypatch), repo.begin().change
    for record in records:
        assert change.append_records([record]).ok
    assert built == []
    assert change.publish("m").problem is None and built == [1]
    assert change.publish("m").problem is None and built == [1]           # nothing left to do
    assert sorted(query(path, "SELECT source_key FROM facts WHERE source_key IN ('n1', 'n2')")) == ["n1", "n2"]


def test_added_facts_whose_normal_database_cannot_be_rebuilt_are_reported_and_it_is_removed(published, monkeypatch):
    repo, _, normal = published
    record, _ = _new(published, "n3"), _count_builds(monkeypatch, "disk full")
    change = repo.begin().change
    assert change.append_records([record]).ok
    published_as = change.publish("m")
    assert "disk full" in published_as.problem and not os.path.exists(normal)


def test_every_caller_that_adds_facts_also_publishes_them():
    """The normal database is rebuilt at `publish`, so a function that appends and never publishes leaves it behind."""
    import ast
    import glob
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    missing = []
    for path in glob.glob(os.path.join(root, "*.py")):
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
            if fn.name in ("append_records", "_append_records"):   # the port's implementations, not callers
                continue
            calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
            adds = any((c.func.attr == "append_records" and getattr(c.func.value, "id", "") != "add_fact_store")
                       or (c.func.attr == "append_fact" and any(k.arg == "change" for k in c.keywords)) for c in calls)
            if adds and not any(c.func.attr == "publish" for c in calls):
                missing.append(f"{os.path.basename(path)}:{fn.name}")
    assert missing == []
