"""Entities and subjects as a user changes them (real processes), over the files and over a database that is the source
of truth. A throwaway config, database and private git repo: never the real ones."""
import json
import os
import sqlite3

import pytest

from test_fact_revisions import world, entry  # noqa: F401  (world is a fixture)
from test_live_wiring import ADD, Env, env, ok, untouched  # noqa: F401  (env is a fixture)


def query(env, statement, *params):
    con = sqlite3.connect(env.db)
    try:
        return con.execute(statement, params).fetchall()
    finally:
        con.close()


def run_sql(env, *statements):
    con = sqlite3.connect(env.db)
    try:
        for statement in statements:
            con.execute(statement)
        con.commit()
    finally:
        con.close()


def visibility(env, statement):
    return query(env, "SELECT visibility FROM facts WHERE statement = ?", statement)[0][0]


def normal_statements(env):
    path = os.path.join(os.path.dirname(env.db), "knowledge-normal.db")
    con = sqlite3.connect(path)
    try:
        return {r[0] for r in con.execute("SELECT statement FROM facts")}
    finally:
        con.close()


def entities_file(env):
    path = os.path.join(env.data_dir, "entities.json")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        data = json.load(f)
    return data["entities"] if isinstance(data, dict) else data


def said(result):
    ok(result)
    return result.stdout + result.stderr


def add(env, statement, subject="alpha"):
    """A fact under a subject the privacy rules know, so only a rule can make it private."""
    known = json.loads(ok(env.cli("privacy", "rules", "--json")))["subject_tags"]
    if subject not in known:
        ok(env.cli("privacy", "tag", subject, "--tag", "normal"))
        env.files, env.head = env.snapshot(), env.commit()          # the rules file is a file either way
    return ok(env.cli("add-fact", statement, "--subject", subject, "--trust", "low", "--no-decay",
                      "--recheck-rationale", "none", "--visibility", "normal"))


# ------------------------------------------------------------------ entities: both storages


def test_entity_commands_write_the_storage_that_is_the_truth(env):
    ok(env.cli("entity", "add", "Zed Person", "--type", "person", "--alias", "zeddy"))
    ok(env.cli("entity", "alias", "Zed Person", "zee"))
    ok(env.cli("entity", "tag", "Zed Person"))
    shown = ok(env.cli("entity", "show", "zee", "--json"))
    assert json.loads(shown)["private"] is True
    assert "no change" in said(env.cli("entity", "tag", "Zed Person"))
    taken = env.cli("entity", "add", "Other", "--type", "person", "--alias", "zee")
    assert taken.returncode != 0 and "zee" in taken.stderr
    if env.live:
        untouched(env)
        assert query(env, "SELECT canonical_name, private FROM entities") == [("Zed Person", 1)]
    else:
        assert [e["canonical_name"] for e in entities_file(env)] == ["Zed Person"] and env.tree() == ""


def test_a_private_entity_raises_the_facts_that_mention_it_and_new_ones(env):
    add(env, "Lunch with Quill was good.")
    assert env.facts()["Lunch with Quill was good."][1] == "normal"
    ok(env.cli("entity", "add", "Quill", "--type", "person", "--private"))
    add(env, "Quill likes tea.")
    if env.live:
        assert visibility(env, "Lunch with Quill was good.") == "private"      # raised at once, no rebuild
        assert visibility(env, "Quill likes tea.") == "private"
        assert query(env, "SELECT COUNT(*) FROM fact_entities")[0][0] == 2
        assert not {"Lunch with Quill was good.", "Quill likes tea."} & normal_statements(env)
        untouched(env)
    else:
        assert env.facts()["Quill likes tea."][1] == "private"


def test_an_entity_dry_run_changes_nothing(env):
    add(env, "Lunch with Quill was good.")
    before = (env.snapshot(), env.facts())
    ok(env.cli("entity", "add", "Quill", "--type", "person", "--private", "--dry-run"))
    assert (env.snapshot(), env.facts()) == before


def test_keywords_become_entities_in_the_storage_that_is_the_truth(env):
    ok(env.cli("privacy", "add-keyword", "Vex"))
    add(env, "Vex came over.")
    assert env.facts()["Vex came over."][1] == "private"
    ok(env.cli("entity", "migrate-keywords"))
    assert json.loads(ok(env.cli("privacy", "rules", "--json")))["keywords"] == []
    add(env, "Vex came over again.")
    assert env.facts()["Vex came over again."][1] == "private"
    if env.live:
        assert query(env, "SELECT canonical_name, private FROM entities") == [("vex", 1)]
        assert entities_file(env) == []
    else:
        assert [e["canonical_name"] for e in entities_file(env)] == ["vex"]


def test_a_new_privacy_rule_applies_to_the_live_database_at_once(env):
    add(env, "Vex came over.")
    assert env.facts()["Vex came over."][1] == "normal"
    ok(env.cli("privacy", "add-keyword", "Vex"))
    if env.live:
        assert visibility(env, "Vex came over.") == "private"
        assert "Vex came over." not in normal_statements(env)


# ------------------------------------------------------------------ subjects: both storages


def test_subject_commands_write_the_storage_that_is_the_truth(env):
    add(env, "Alpha fact.")
    head = env.commit()
    ok(env.cli("subject", "alias", "alpha", "first"))
    ok(env.cli("subject", "describe", "alpha", "The first one."))
    assert "no change" in said(env.cli("subject", "describe", "alpha", "The first one."))
    assert env.cli("subject", "alias", "nothing", "x").returncode != 0
    ok(env.cli("subject", "deprecate", "alpha"))
    shown = json.loads(ok(env.cli("subject", "show", "alpha", "--json")))
    if env.live:
        assert env.commit() == head and not os.path.exists(os.path.join(env.data_dir, "subjects.json"))
        assert query(env, "SELECT description, deprecated FROM subjects WHERE name = 'alpha'") == [("The first one.", 1)]
        assert query(env, "SELECT alias FROM subject_aliases") == [("first",)]
        assert shown["aliases"] == ["first"]
    else:
        assert env.commit() != head and env.tree() == ""


def test_a_live_edit_keeps_what_a_file_could_not_hold(world):  # noqa: F811
    env = Env(world, True)
    add(env, "Alpha fact.")
    run_sql(env, "INSERT INTO subjects (name) VALUES ('Not A Slug')",
            "INSERT INTO subject_aliases (subject_id, alias) SELECT id, 'Old Name' FROM subjects WHERE name = 'alpha'")
    ok(env.cli("subject", "alias", "alpha", "first"))
    ok(env.cli("subject", "deprecate", "alpha"))
    assert sorted(query(env, "SELECT alias FROM subject_aliases")) == [("Old Name",), ("first",)]


def test_merge_moves_measurements(live):
    if not query(live, "SELECT 1 FROM sqlite_master WHERE name = 'measurements'"):
        run_sql(live, "CREATE TABLE measurements (id INTEGER PRIMARY KEY, subject_id INTEGER NOT NULL "
                      "REFERENCES subjects(id))", "INSERT INTO measurements (subject_id) "
                      "SELECT id FROM subjects WHERE name = 'beta'")
    ok(live.cli("subject", "merge", "beta", "alpha"))
    assert query(live, "SELECT COUNT(*) FROM measurements m LEFT JOIN subjects s ON s.id = m.subject_id "
                       "WHERE s.name IS NOT 'alpha'") == [(0,)]


# ------------------------------------------------------------------ merge


@pytest.fixture
def live(world):  # noqa: F811
    env = Env(world, True)
    add(env, "Alpha fact.")
    add(env, "Beta fact.", "beta")
    add(env, "Under beta.", "gamma")
    run_sql(env, "UPDATE subjects SET parent_id = (SELECT id FROM subjects WHERE name = 'beta'), "
                 "parent_relation = 'broader' WHERE name = 'gamma'",
            "INSERT INTO subject_aliases (subject_id, alias) SELECT id, 'b' FROM subjects WHERE name = 'beta'")
    return env


def subjects_of(env):
    return dict(query(env, "SELECT f.statement, s.name FROM facts f JOIN subjects s ON s.id = f.subject_id"))


def test_merge_moves_everything_and_leaves_the_old_name_as_an_alias(live):
    out = said(live.cli("subject", "merge", "beta", "alpha"))
    assert "snapshot: " in out and "moved 1 fact(s)" in out and "Rebuild" not in out
    assert subjects_of(live)["Beta fact."] == "alpha"
    assert query(live, "SELECT COUNT(*) FROM subjects WHERE name = 'beta'") == [(0,)]
    assert sorted(query(live, "SELECT a.alias, s.name FROM subject_aliases a JOIN subjects s ON s.id = a.subject_id")) == [
        ("b", "alpha"), ("beta", "alpha")]
    assert query(live, "SELECT p.name FROM subjects s JOIN subjects p ON p.id = s.parent_id "
                       "WHERE s.name = 'gamma'") == [("alpha",)]
    ok(live.cli("approve", query(live, "SELECT source_key FROM facts WHERE statement = 'Beta fact.'")[0][0]))
    assert subjects_of(live)["Beta fact."] == "alpha"                          # a later save keeps the new subject
    ok(live.cli("db", "export", "--dir", os.path.join(live.data_dir, "..", "export")))
    ok(live.cli("db", "verify", "--dir", os.path.join(live.data_dir, "..", "export")))
    add(live, "Filed by the old name.", "beta")
    assert subjects_of(live)["Filed by the old name."] == "alpha"
    untouched(live)


def test_merge_into_a_child_takes_the_old_place(live):
    ok(live.cli("subject", "merge", "beta", "gamma"))
    assert query(live, "SELECT parent_id FROM subjects WHERE name = 'gamma'") == [(None,)]


@pytest.mark.parametrize("old, into, said", [
    ("beta", "beta", "into itself"),
    ("nothing", "alpha", "unknown subject"),
    ("alpha", "nothing", "unknown subject"),
    ("b", "alpha", "unknown subject"),
    ("alpha", "old-one", "is deprecated"),
])
def test_merge_refusals_change_nothing(live, old, into, said):
    run_sql(live, "INSERT INTO subjects (name, deprecated) VALUES ('old-one', 1)")
    before = query(live, "SELECT * FROM subjects"), subjects_of(live)
    refused = live.cli("subject", "merge", old, into)
    assert refused.returncode != 0 and said in refused.stderr
    assert (query(live, "SELECT * FROM subjects"), subjects_of(live)) == before


def test_merge_never_takes_a_private_subject_into_a_public_one(live):
    ok(live.cli("privacy", "tag", "beta"))
    refused = live.cli("subject", "merge", "beta", "alpha")
    assert refused.returncode != 0 and "private" in refused.stderr
    assert subjects_of(live)["Beta fact."] == "beta"
    ok(live.cli("privacy", "tag", "alpha"))
    ok(live.cli("subject", "merge", "beta", "alpha"))


def test_merge_into_a_private_subject_raises_what_moves(live):
    ok(live.cli("privacy", "tag", "alpha"))
    assert visibility(live, "Beta fact.") == "normal"
    ok(live.cli("subject", "merge", "beta", "alpha"))
    assert visibility(live, "Beta fact.") == visibility(live, "Under beta.") == "private"
    assert not {"Beta fact.", "Under beta."} & normal_statements(live)


def test_a_merge_dry_run_changes_nothing(live):
    before = query(live, "SELECT * FROM subjects"), subjects_of(live)
    assert "dry run: would merge subject beta into alpha" in said(live.cli("subject", "merge", "beta", "alpha", "--dry-run"))
    assert (query(live, "SELECT * FROM subjects"), subjects_of(live)) == before


def test_merge_needs_the_database_to_be_the_truth(world):  # noqa: F811
    env = Env(world, False)
    refused = env.cli("subject", "merge", "beta", "alpha")
    assert refused.returncode != 0 and "source of truth" in refused.stderr
    untouched(env)
