"""The side-by-side period and the way back, run as real processes on a synthetic world."""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from knowledge.database import migration_rules
from knowledge.cutover import compare_store  # noqa: E402
from test_switch import World, git  # noqa: E402

ADD = ("--subject", "topic-a", "--trust", "low", "--not-personal", "--no-decay", "--recheck-rationale", "r")


@pytest.fixture
def built(tmp_path):
    world = World(tmp_path)
    world.ok(script="knowledge.app.build")
    world.shadow = os.path.join(world.dbdir, "shadow", "knowledge.db")
    return world


def _key(world, statement, db=None):
    with sqlite3.connect(db or world.db) as con:
        return con.execute("SELECT source_key FROM facts WHERE statement = ?", (statement,)).fetchone()[0]


def _exercise(world, db):
    """Every kind of write; `db` is where a new fact's key can be read."""
    world.ok("add-fact", "First new claim.", *ADD)
    world.ok("add-fact", "Second new claim.", *ADD)
    world.ok("add-fact", "A claim on a new subject.", "--subject", "brand-new", "--trust", "low", "--not-personal",
             "--no-decay", "--recheck-rationale", "r")
    first, second = _key(world, "First new claim.", db), _key(world, "Second new claim.", db)
    world.ok("approve", first, second)
    world.ok("set-visibility", second, "private", "--reason", "r")
    world.ok("supersede", first, "--by", second, "--reason", "r")
    world.ok("retract", "p-1", "--reason", "r")
    world.ok("entity", "add", "Example Widget Works", "--type", "organization")
    world.ok("privacy", "add-keyword", "second new")
    world.ok("subject", "describe", "topic-a", "Described after the fact.")


def test_every_write_reaches_the_second_database_and_matches_a_fresh_build(built):
    before = built.digest()
    built.ok("db", "compare-start")
    assert built.digest() == before                                  # the configured database is not touched
    _exercise(built, built.shadow)
    out = built.ok("db", "compare")
    assert "0 failure(s), 0 kind(s) of difference" in out and "not ready" in out, out
    assert "10 write(s)" in out, out
    built.ok("db", "compare-stop")
    assert not os.path.exists(os.path.dirname(built.shadow))
    assert built.cli("db", "compare").returncode == 1


def test_a_write_the_second_database_missed_is_reported(built):
    built.ok("db", "compare-start")
    built.ok("add-fact", "Kept in step.", *ADD)
    with sqlite3.connect(built.shadow) as con:
        con.execute("UPDATE facts SET statement = 'drifted' WHERE statement = 'Kept in step.'")
    r = built.cli("db", "compare")
    assert r.returncode == 1 and "differs: facts" in r.stdout, r.stdout + r.stderr


def test_a_write_the_second_database_refuses_still_reaches_the_files(built):
    built.ok("db", "compare-start")
    with sqlite3.connect(built.shadow) as con:
        con.execute("PRAGMA application_id = 0")
    built.ok("add-fact", "Saved to the files all the same.", *ADD)
    assert b"Saved to the files all the same." in built.data_files()["general_facts.json"]
    r = built.cli("db", "compare")
    assert "failed: add:" in r.stdout, r.stdout + r.stderr


def test_switching_back_writes_the_changes_into_the_files_and_rebuilds_the_same_data(built):
    built.ok("db", "switch")
    _exercise(built, built.db)
    live = os.path.join(built.dbdir, "live-copy.db")
    with sqlite3.connect(built.db) as source, sqlite3.connect(live) as copy:
        source.backup(copy)
    files, head, db = built.data_files(), git(built.data, "rev-parse", "HEAD"), built.digest()
    out = built.ok("db", "switch-back", "--dry-run")
    assert "differs" not in out, out
    assert built.data_files() == files and built.digest() == db and git(built.data, "rev-parse", "HEAD") == head
    out = built.ok("db", "switch-back")
    assert built.rows("PRAGMA application_id") == [(0,)] and not any(map(os.path.exists, built.markers))
    assert git(built.data, "status", "--porcelain", "--untracked-files=all") == ""
    assert compare_store.differences(live, built.db) == [], out
    built.ok(script="knowledge.app.build")                                      # and an ordinary rebuild still does
    assert compare_store.differences(live, built.db) == []
    built.ok("add-fact", "Back on the files.", *ADD)
    assert b"Back on the files." in built.data_files()["general_facts.json"]


def test_a_switch_back_that_would_lose_or_expose_something_changes_nothing(built):
    built.ok("db", "switch")
    key = built.rows("SELECT source_key FROM facts WHERE visibility = 'normal' LIMIT 1")[0][0]
    with sqlite3.connect(built.db) as con:
        con.execute("UPDATE facts SET statement = 'changed outside any write path' WHERE source_key = ?", (key,))
    files, db = built.data_files(), built.digest()
    r = built.cli("db", "switch-back")
    assert r.returncode == 1 and "would not hold" in r.stderr, r.stdout + r.stderr
    with sqlite3.connect(built.db) as con:
        con.execute("UPDATE facts SET visibility = 'private' WHERE source_key = ?", (key,))
    r = built.cli("db", "switch-back", "--accept-differences")
    assert r.returncode == 1 and "show or lose" in r.stderr and "private fact" in r.stderr, r.stdout + r.stderr
    assert built.data_files() == files and built.rows("PRAGMA application_id") == [(migration_rules.LIVE_APPLICATION_ID,)]
    assert built.digest() != db and all(map(os.path.exists, built.markers))


def test_switching_back_keeps_a_renamed_subject_under_its_new_name(built):
    built.ok("db", "switch")
    built.ok("subject", "rename", "topic-b", "topic-renamed")
    built.ok("db", "switch-back")
    built.ok(script="knowledge.app.build")
    assert built.rows("SELECT COUNT(*) FROM subjects WHERE name = 'topic-b'") == [(0,)]
    assert built.rows("SELECT COUNT(*) FROM facts f JOIN subjects s ON s.id = f.subject_id "
                      "WHERE s.name = 'topic-renamed'")[0][0] > 0


def test_there_is_nothing_to_go_back_from_or_compare_against_in_the_wrong_mode(built):
    assert built.cli("db", "switch-back").returncode == 1
    built.ok("db", "switch")
    r = built.cli("db", "compare-start")
    assert r.returncode == 1 and "already the source of truth" in r.stderr


def test_renaming_the_subject_of_entries_without_a_key_keeps_their_keys(built):
    built.ok("db", "switch")
    before = built.rows("SELECT f.source_key FROM facts f JOIN subjects s ON s.id = f.subject_id WHERE s.name = 'legacy'")
    assert before and before[0][0].startswith("legacy-")
    built.ok("subject", "rename", "legacy", "older-things")
    built.ok("db", "switch-back")
    built.ok(script="knowledge.app.build")
    assert built.rows("SELECT f.source_key FROM facts f JOIN subjects s ON s.id = f.subject_id "
                      "WHERE s.name = 'older-things'") == before


@pytest.mark.parametrize("sql", ["DELETE FROM facts WHERE source_key = ?",
                                 "UPDATE facts SET source_key = 'another' WHERE source_key = ?"])
def test_a_private_fact_that_is_gone_or_has_another_key_counts_as_exposed(built, tmp_path, sql):
    key = built.rows("SELECT source_key FROM facts WHERE visibility = 'private' LIMIT 1")[0][0]
    other = str(tmp_path / "other.db")
    with sqlite3.connect(built.db) as source, sqlite3.connect(other) as copy:
        source.backup(copy)
    with sqlite3.connect(other) as con:
        con.execute(sql, (key,))
    assert compare_store.exposed(built.db, other) == [key]


@pytest.mark.parametrize("replaced", [False, True])
def test_a_switch_back_that_died_part_way_names_itself_and_finishes(built, replaced):
    built.ok("db", "switch")
    os.remove(built.markers[0])
    git(built.data, "commit", "-qam", "switch back: the data marker is gone")
    if replaced:                                        # the database is a build again, its marker still there
        with sqlite3.connect(built.db) as con:
            con.execute("PRAGMA application_id = 0")
        with open(built.markers[1], "w") as f:
            f.write('{"returning": true}')
        r = built.cli("retract", "p-1", "--reason", "r")
        assert r.returncode == 1 and "db switch-back" in r.stderr, r.stderr
        r = built.cli("db", "switch")                   # must not send this person to a snapshot, the old live database
        assert r.returncode == 1 and "db switch-back" in r.stderr, r.stderr
    built.ok("db", "switch-back")
    assert built.rows("PRAGMA application_id") == [(0,)] and not any(map(os.path.exists, built.markers))


def test_a_write_the_files_refused_is_not_repeated_on_the_second_database(built):
    built.ok("db", "compare-start")
    with open(os.path.join(built.data, "stray.txt"), "w") as f:
        f.write("x")
    assert built.cli("entity", "add", "Example Widget Works", "--type", "organization").returncode != 0
    assert built.cli("privacy", "add-keyword", "widget").returncode != 0
    assert "0 write(s), 0 failure(s), 0 kind(s)" in built.cli("db", "compare").stdout.replace(": 0 day(s), ", ": ")


def test_the_switch_waits_for_the_side_by_side_period_to_be_ended(built):
    built.ok("db", "compare-start")
    built.ok("db", "switch", "--dry-run")
    r = built.cli("db", "switch")
    assert r.returncode == 1 and "compare-stop" in r.stderr, r.stdout + r.stderr
    built.ok("db", "compare-stop")
    built.ok("db", "switch")
