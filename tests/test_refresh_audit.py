"""Audit findings on `db refresh`: subject changes must arrive (privacy), a moved input must not duplicate rows, and
an identifier moving between sources must merge."""
import json
import os
import shutil
import sqlite3

import pytest

from knowledge.database import migration_rules
from knowledge.cutover import refresh_rules
from knowledge.cutover.refresh_store import SqliteRefreshStore
from test_refresh import cli, rows, sql, world  # noqa: F401  (world is a fixture)


def live(db):
    sql(db, f"PRAGMA application_id = {migration_rules.LIVE_APPLICATION_ID}")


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


def test_subjects_and_entities_are_the_databases_whatever_the_files_say(world):
    env, db, root = world
    live(db)
    sql(db, "UPDATE subjects SET description = 'curated' WHERE name = 'tea'",
        "INSERT INTO subject_aliases (subject_id, alias) SELECT id, 'chai' FROM subjects WHERE name = 'tea'",
        "INSERT INTO entities (entity_key, canonical_name, name_norm, type) VALUES ('k', 'Kay', 'kay', 'person')")
    before = {t: rows(db, t) for t in ("subjects", "subject_aliases", "entities")}
    subjects(root, lambda by, all_: all_.append({"name": "tea", "domain": "general", "parent": "topic-a",
                                                 "description": "from the file", "aliases": ["infusion"]}))
    assert "already up to date" in cli(env, "db", "refresh")
    assert {t: rows(db, t) for t in before} == before


def test_an_old_name_the_database_made_an_alias_is_not_added_again(world):
    env, db, root = world
    live(db)
    sql(db, "UPDATE subjects SET name = 'infusion' WHERE name = 'tea'",
        "INSERT INTO subject_aliases (subject_id, alias) SELECT id, 'tea' FROM subjects WHERE name = 'infusion'")
    before = rows(db, "subjects")
    cli(env, "db", "refresh")                                                  # the fact files still say "tea"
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


def test_a_refresh_keeps_a_renamed_and_moved_subject(world):
    env, db, root = world
    live(db)
    cli(env, "subject", "rename", "tea", "infusion")
    cli(env, "subject", "parent", "infusion", "topic-a")
    before = rows(db, "subjects"), rows(db, "subject_aliases")
    subjects(root, lambda by, all_: all_.append({"name": "tea", "description": "stale"}))
    cli(env, "db", "refresh")
    assert (rows(db, "subjects"), rows(db, "subject_aliases")) == before


@pytest.mark.parametrize("command", [("merge", "tea", "topic-a"), ("rename", "tea", "infusion")])
def test_a_refresh_works_after_a_subject_took_another_name(world, command):
    env, db, root = world
    live(db)
    cli(env, "subject", *command)
    before = rows(db, "subjects"), rows(db, "subject_aliases")
    cli(env, "db", "refresh")                                                  # the fact files still say "tea"
    cli(env, "db", "refresh")
    assert (rows(db, "subjects"), rows(db, "subject_aliases")) == before


@pytest.mark.parametrize("command, now", [(("merge", "tea", "topic-a"), "topic-a"), (("rename", "tea", "infusion"), "infusion")])
def test_a_refresh_works_when_the_inputs_name_both_names(world, command, now):
    env, db, root = world
    live(db)
    cli(env, "subject", *command)
    before = rows(db, "subjects"), rows(db, "subject_aliases")
    subjects(root, lambda by, all_: all_.extend(
        [{"name": n} for n in ("tea", now) if n not in by]))
    cli(env, "db", "refresh")
    assert (rows(db, "subjects"), rows(db, "subject_aliases")) == before


def test_a_refresh_works_after_a_rename_and_then_a_merge(world):
    env, db, root = world
    live(db)
    cli(env, "subject", "rename", "tea", "infusion")
    cli(env, "subject", "merge", "infusion", "topic-a")
    before = rows(db, "subjects"), rows(db, "subject_aliases")
    subjects(root, lambda by, all_: all_.extend([{"name": n} for n in ("tea", "infusion") if n not in by]))
    cli(env, "db", "refresh")
    assert (rows(db, "subjects"), rows(db, "subject_aliases")) == before
