"""The LearnHarness bridge has its own SQL and visibility rule over knowledge-normal.db (a deliberate privacy
barrier: it ships as a plugin asset and never opens the full database). These tests keep that rule from drifting
away from normal mode in `modes_store`: the bridge may be stricter, never looser. Throwaway databases only.
"""
import importlib.util
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from codebase import CODE_ROOT, REPO
from knowledge.app import normal_db
from knowledge.build import local_buildfiles
from knowledge.privacy import modes, privacy
from knowledge.recall import fact_queries, modes_store

BRIDGE = Path(REPO) / "integrations" / "learnharness" / "plugin" / "assets" / "knowledge_bridge.py"

# (id, subject, status, visibility). Every statement holds "banana", so one search reaches all of them.
FACTS = [
    (1, "alpha", "active", "normal"),
    (2, "alpha", "pending", "normal"),
    (3, "alpha", "active", "private"),
    (4, "alpha", "superseded", "normal"),   # retired
    (5, "alpha", "retracted", "normal"),    # retired
    (6, "hush", "active", "normal"),        # subject tagged private, row not yet floored
    (7, "hush-child", "active", "normal"),  # child of a private subject, flagged private as the build does it
    (8, "stray-child", "active", "normal"),  # child of a private subject whose own flag was never set
    (9, "topic-child", "active", "normal"),
    (10, "hush", "active", "private"),
]
# name, parent, private
SUBJECTS = [("alpha", None, 0), ("hush", None, 1), ("hush-child", "hush", 1), ("stray-child", "hush", 0),
            ("topic", None, 0), ("topic-child", "topic", 0)]
VISIBLE = {1, 9}
# modes_store looks only at the fact's own subject flag; the normal-db build walks the whole parent chain.
BRIDGE_STRICTER = {8}


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.setattr(sys, "argv", [str(BRIDGE), REPO])
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec = importlib.util.spec_from_file_location("learnharness_knowledge_bridge", BRIDGE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _databases(tmp_path, subjects=(), facts=()):
    """A full database from the real schema, and the normal-only database built from it."""
    full = str(tmp_path / "full.db")
    con = sqlite3.connect(full)
    con.executescript(Path(CODE_ROOT, "schema.sql").read_text(encoding="utf-8"))
    ids = {}
    for name, parent, private in subjects:
        ids[name] = con.execute("INSERT INTO subjects (name, parent_id, private) VALUES (?,?,?)",
                                (name, ids.get(parent), private)).lastrowid
    for fid, subject, status, visibility in facts:
        con.execute("""INSERT INTO facts (id, subject_id, statement, trust_level, status, visibility, source_key,
                       freshness) VALUES (?,?,?,'medium',?,?,?,'unreviewed')""",
                    (fid, ids[subject], f"Banana fact number {fid}.", status, visibility, f"k{fid}"))
    con.commit()
    con.close()
    out = tmp_path / "normal"
    out.mkdir()
    normal_db.build_normal_atomic(local_buildfiles, full, str(out), privacy.Rules())
    return full, SimpleNamespace(db_dir=str(out))


def _bridge_view(bridge, locations):
    """What each of the bridge's reads shows: (search ids, get_fact ids, {subject: count})."""
    db = bridge.connection(locations)
    try:
        searched = {row["id"] for row in bridge.search(db, {"terms": "banana", "limit": 25})}
        fetched = {fid for fid, *_ in FACTS if bridge.get_fact(db, {"source_key": f"k{fid}"})}
        counted = {row["name"]: row["active_facts"] for row in bridge.subjects(db, {"limit": 100})}
    finally:
        db.close()
    return searched, fetched, counted


def _store_view(full):
    con = fact_queries.connect(full)
    try:
        session = modes.Session("normal")
        listed = {row["id"] for row in modes_store.list_facts(session, con, limit=50)}
        searched = {row["id"] for row in modes_store.search_facts(session, con, "banana", limit=50)}
        fetched = {fid for fid, *_ in FACTS if modes_store.get_fact(session, con, f"k{fid}")}
        counted = {row["name"]: row["n_facts"] for row in modes_store.list_subjects(session, con) if row["n_facts"]}
    finally:
        con.close()
    assert listed == searched == fetched
    return listed, counted


def test_bridge_shows_what_normal_mode_shows_or_less(tmp_path, bridge):
    full, locations = _databases(tmp_path, SUBJECTS, FACTS)
    searched, fetched, counted = _bridge_view(bridge, locations)
    store_ids, store_counts = _store_view(full)
    assert searched == fetched == VISIBLE
    assert store_ids - searched == BRIDGE_STRICTER
    assert not searched - store_ids, "the bridge shows facts that normal mode hides"
    assert counted == {"alpha": 1, "topic-child": 1}
    assert store_counts == {**counted, "stray-child": 1}


@pytest.mark.parametrize("status", ["pending", "superseded", "retracted"])
def test_bridge_applies_its_own_status_rule(tmp_path, bridge, status):
    """The build copies pending and retired facts, so the bridge cannot rely on the build alone to hide them."""
    _, locations = _databases(tmp_path, SUBJECTS, FACTS)
    con = sqlite3.connect(os.path.join(locations.db_dir, "knowledge-normal.db"))
    with con:
        con.execute("UPDATE facts SET status = ? WHERE id = 1", (status,))
    con.close()
    searched, fetched, counted = _bridge_view(bridge, locations)
    assert searched == fetched == VISIBLE - {1}
    assert counted == {"topic-child": 1}


def test_normal_database_cannot_hold_a_private_fact(tmp_path):
    _, locations = _databases(tmp_path, SUBJECTS, FACTS)
    con = sqlite3.connect(os.path.join(locations.db_dir, "knowledge-normal.db"))
    assert not con.execute("SELECT 1 FROM facts WHERE visibility != 'normal'").fetchall()
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE facts SET visibility = 'private' WHERE id = 1")
    con.close()


def test_empty_database(tmp_path, bridge):
    full, locations = _databases(tmp_path)
    assert _bridge_view(bridge, locations) == (set(), set(), {})
    assert _store_view(full) == (set(), {})
