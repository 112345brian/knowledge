"""Audit findings on `db refresh`: subject changes must arrive (privacy), a moved input must not duplicate rows, and
an identifier moving between sources must merge."""
import json
import os
import shutil
import sqlite3

import pytest

import build_rules
import refresh_rules
from refresh_store import SqliteRefreshStore
from test_refresh import cli, rows, sql, world  # noqa: F401  (world is a fixture)


def live(db):
    sql(db, f"PRAGMA application_id = {build_rules.LIVE_APPLICATION_ID}")


def query(db, statement):
    con = sqlite3.connect(db)
    try:
        return con.execute(statement).fetchall()
    finally:
        con.close()


def private_dir(root):
    return os.path.join(root, "data")


def subjects(root, change):
    path = os.path.join(private_dir(root), "subjects.json")
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    change({s["name"]: s for s in data["subjects"]}, data["subjects"])
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)


def normal_statements(db):
    return [r[0] for r in query(os.path.join(os.path.dirname(db), "knowledge-normal.db"), "SELECT statement FROM facts")]


def test_a_subject_moved_under_a_private_subject_takes_its_facts_private(world):
    env, db, root = world
    live(db)
    cli(env, "db", "refresh")
    assert "Normal one." in normal_statements(db)                                 # g-3, subject tea
    subjects(root, lambda by, all_: all_.extend([{"name": "topic-f", "domain": "example"},
                                                 {"name": "tea", "domain": "general", "parent": "topic-f"}]))
    cli(env, "db", "refresh")
    assert query(db, "SELECT p.name FROM subjects s JOIN subjects p ON p.id = s.parent_id WHERE s.name = 'tea'") == [("topic-f",)]
    assert query(db, "SELECT visibility FROM facts WHERE source_key = 'g-3'") == [("private",)]
    assert "Normal one." not in normal_statements(db)
    assert "already up to date" in cli(env, "db", "refresh")


def test_renames_aliases_and_deprecation_arrive(world):
    env, db, root = world
    live(db)
    subjects(root, lambda by, all_: all_.append({"name": "tea", "domain": "general", "aliases": ["chai"]}))
    cli(env, "db", "refresh")
    tea = query(db, "SELECT id FROM subjects WHERE name = 'tea'")
    assert query(db, "SELECT alias FROM subject_aliases") == [("chai",)]

    def rename(by, all_):
        by["tea"].update(name="infusion", aliases=["tea"])                        # facts still say "tea"
        by["topic-b"].update(deprecated=True, replaced_by="topic-a", description="old")
    subjects(root, rename)
    cli(env, "db", "refresh")
    assert query(db, "SELECT id FROM subjects WHERE name = 'infusion'") == tea     # same row: the facts follow
    assert query(db, "SELECT COUNT(*) FROM subjects WHERE name = 'tea'") == [(0,)]
    assert query(db, "SELECT alias FROM subject_aliases") == [("tea",)]            # chai was removed
    assert query(db, "SELECT s.deprecated, r.name, s.description FROM subjects s JOIN subjects r "
                     "ON r.id = s.replaced_by_subject_id WHERE s.name = 'topic-b'") == [(1, "topic-a", "old")]
    assert "already up to date" in cli(env, "db", "refresh")

    def undo(by, all_):
        by["infusion"].pop("aliases")
        all_.append({"name": "tea", "domain": "general"})                          # the old name is its own subject again
        del by["topic-b"]["deprecated"], by["topic-b"]["replaced_by"]
    subjects(root, undo)
    cli(env, "db", "refresh")
    assert query(db, "SELECT deprecated, replaced_by_subject_id FROM subjects WHERE name = 'topic-b'") == [(0, None)]
    assert query(db, "SELECT alias FROM subject_aliases") == []


def test_a_missing_subjects_file_keeps_the_hierarchy(world):
    env, db, root = world
    live(db)
    os.remove(os.path.join(private_dir(root), "subjects.json"))
    before = rows(db, "subjects")
    cli(env, "db", "refresh")
    assert rows(db, "subjects") == before


def move_input(env, root, setting, old, new):
    shutil.move(os.path.join(root, old), os.path.join(root, new))
    path = env["KNOWLEDGE_CONFIG"]
    with open(path, encoding="utf-8") as f:
        text = f.read()
    assert f"~/{old}" in text
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.replace(f"~/{old}", f"~/{new}"))


@pytest.mark.parametrize("setting,old,table", [("CONCERTS_CSV", "concerts.csv", "concert_attendances"),
                                                ("RYM_EXPORT_CSV", "rym.csv", "albums"),
                                                ("SCROBBLES_JSON", "scrobbles.json", "scrobbles")])
def test_a_moved_input_file_does_not_duplicate_its_rows(world, setting, old, table):
    env, db, root = world
    live(db)
    cli(env, "db", "refresh")
    count = query(db, f"SELECT COUNT(*) FROM {table}")
    move_input(env, root, setting, old, "moved-" + old)
    cli(env, "db", "refresh")
    assert query(db, f"SELECT COUNT(*) FROM {table}") == count
    assert query(db, f"SELECT DISTINCT i.path FROM {table} t JOIN import_sources i ON i.id = t.import_source_id") == [(f"~/moved-{old}",)]
    assert "already up to date" in cli(env, "db", "refresh")


def test_an_identifier_that_moves_to_another_source_is_merged(world):
    env, db, root = world
    live(db)
    notes = os.path.join(root, "vault", "sources")

    def edit(name, change):
        with open(os.path.join(notes, name), encoding="utf-8") as f:
            text = f.read()
        with open(os.path.join(notes, name), "w", encoding="utf-8") as f:
            f.write(change(text))
    edit("alpha2020.md", lambda t: t.replace("doi: 10.1000/alpha2020\n", "").replace("pmid: 1230\n", "")
         .replace("url: https://example.org/alpha2020\n", ""))
    edit("beta2021.md", lambda t: t.replace("10.1000/beta2021", "10.1000/alpha2020"))
    cli(env, "db", "refresh")
    assert query(db, "SELECT s.citekey FROM source_identifiers i JOIN sources s ON s.id = i.source_id "
                     "WHERE i.value = '10.1000/alpha2020'") == [("beta2021",)]


def test_a_constraint_the_merge_cannot_satisfy_is_a_refresh_error_that_changes_nothing(world):
    env, db, root = world
    live(db)
    store = SqliteRefreshStore(db)
    before = rows(db, "subjects")
    with pytest.raises(refresh_rules.RefreshError, match="UNIQUE"):
        with store.session(db) as session:
            session.insert("authors", {"name": "Twice"})
            session.insert("authors", {"name": "Twice"})
    assert rows(db, "subjects") == before
    assert query(db, "SELECT COUNT(*) FROM authors WHERE name = 'Twice'") == [(0,)]


def test_a_row_removed_while_the_input_moved_is_removed(world):
    env, db, root = world
    live(db)
    count = query(db, "SELECT COUNT(*) FROM concert_attendances")[0][0]
    path = os.path.join(root, "concerts.csv")
    with open(path, encoding="utf-8-sig") as f:
        lines = f.read().splitlines()
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write("\n".join(lines[:1] + lines[2:]) + "\n")
    move_input(env, root, "CONCERTS_CSV", "concerts.csv", "moved.csv")
    cli(env, "db", "refresh")
    assert query(db, "SELECT COUNT(*) FROM concert_attendances") == [(count - 1,)]


def test_merging_two_subjects_is_refused_and_changes_nothing(world):
    env, db, root = world
    live(db)
    subjects(root, lambda by, all_: all_.append({"name": "coffee", "domain": "general", "aliases": ["tea"]}))
    before = rows(db, "subjects")
    out = cli(env, "db", "refresh", ok=False)
    assert "cannot merge two subjects" in out, out
    assert rows(db, "subjects") == before


def listed_tea(world, **entry):
    """A live database in which subjects.json lists `tea` (one fact, g-3) and the last refresh recorded it."""
    env, db, root = world
    subjects(root, lambda by, all_: all_.append({"name": "tea", "domain": "general", **entry}))
    cli(env, "build")
    live(db)
    assert query(db, "SELECT listed FROM subjects WHERE name = 'tea'") == [(1,)]
    assert query(db, "SELECT listed FROM subjects WHERE name = 'coffee'") == [(0,)]       # only facts name it
    return env, db, root


def refused(env, db, root, change):
    before = {t: rows(db, t) for t in ("subjects", "subject_aliases", "facts", "sources")}
    subjects(root, change)
    out = cli(env, "db", "refresh", ok=False)
    assert "tea" in out and "alias" in out and "restore" in out, out
    assert {t: rows(db, t) for t in before} == before
    return out


def test_a_listed_subject_renamed_without_its_old_name_is_refused(world):
    env, db, root = listed_tea(world)
    refused(env, db, root, lambda by, all_: by["tea"].update(name="infusion"))             # facts still say "tea"


def test_a_listed_subject_removed_is_refused_even_when_nothing_names_it_any_more(world):
    env, db, root = listed_tea(world, parent="topic-a")
    path = os.path.join(private_dir(root), "general_facts.json")
    with open(path, encoding="utf-8") as f:
        facts = [e for e in json.load(f) if e["subject"] != "tea"]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(facts, f)
    os.remove(os.path.join(private_dir(root), "fact_revisions.jsonl"))
    refused(env, db, root, lambda by, all_: all_.remove(by["tea"]))


def test_a_renamed_listed_subject_that_keeps_its_old_name_as_an_alias_is_merged(world):
    env, db, root = listed_tea(world)
    subjects(root, lambda by, all_: by["tea"].update(name="infusion", aliases=["tea"]))
    cli(env, "db", "refresh")
    assert query(db, "SELECT s.name, s.listed FROM facts f JOIN subjects s ON s.id = f.subject_id "
                     "WHERE f.source_key = 'g-3'") == [("infusion", 1)]


def test_removing_a_subject_only_facts_name_or_one_without_facts_is_not_refused(world):
    env, db, root = listed_tea(world)
    subjects(root, lambda by, all_: all_.remove(by["topic-b"]))                            # listed, but facts name it
    subjects(root, lambda by, all_: all_.append({"name": "topic-b", "domain": "example"}))
    subjects(root, lambda by, all_: all_.remove(by["topic-a-law"]))
    sql(db, "DELETE FROM fact_entities", "UPDATE facts SET subject_id = (SELECT id FROM subjects WHERE name = 'coffee') "
            "WHERE subject_id = (SELECT id FROM subjects WHERE name = 'topic-a-law')")
    cli(env, "db", "refresh")
    assert query(db, "SELECT listed FROM subjects WHERE name = 'topic-a-law'") == [(0,)]


def test_a_missing_subjects_file_is_not_a_vanished_subject(world):
    env, db, root = listed_tea(world)
    os.remove(os.path.join(private_dir(root), "subjects.json"))
    before = rows(db, "subjects")
    cli(env, "db", "refresh")
    assert rows(db, "subjects") == before


def test_listed_stays_out_of_the_normal_database(world):
    env, db, root = listed_tea(world)
    cli(env, "db", "refresh")
    normal = os.path.join(os.path.dirname(db), "knowledge-normal.db")
    assert "listed" not in [r[1] for r in query(normal, "PRAGMA table_info(subjects)")]
