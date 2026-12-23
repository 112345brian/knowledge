"""Entities and subjects as a user changes them (real processes), over the files and over a database that is the source
of truth. A throwaway config, database and private git repo: never the real ones."""
from codebase import CODE_ROOT as CODE
import importlib.util
import json
import os
import sqlite3
from types import SimpleNamespace

import pytest

from test_fact_revisions import world, entry, locs  # noqa: F401  (world is a fixture)
from knowledge.build import local_stores
from knowledge.base.locations import Locations
from test_private_git import git
from test_live_wiring import REPO, Env, env, ok, untouched  # noqa: F401  (env is a fixture)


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


# ------------------------------------------------------------------ parent and rename: both storages


@pytest.fixture
def tree(env, world):  # noqa: F811
    env.world = world
    add(env, "Alpha fact.")
    add(env, "Beta fact.", "beta")
    rebuild(env)                        # files: the commands know the subjects of the built database
    return env


def parent_of(env, name):
    return json.loads(ok(env.cli("subject", "show", name, "--json")))["parent"]


def file_entries(env):
    with open(os.path.join(env.data_dir, "subjects.json")) as f:
        return {e["name"]: e for e in json.load(f)["subjects"]}


def rebuild(env):
    """What a files user does after an edit: build the database again from the files."""
    if env.live:
        return
    built, file = sqlite3.connect(":memory:"), sqlite3.connect(env.db)
    built.row_factory = sqlite3.Row
    built.execute("PRAGMA foreign_keys = ON")
    with open(os.path.join(CODE, "schema.sql")) as f:
        built.executescript(f.read())
    spec = importlib.util.spec_from_file_location("hierarchy", os.path.join(CODE, "ingest", "seed_subject_hierarchy.py"))
    hierarchy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hierarchy)
    hierarchy.DATA_DIR = env.data_dir
    where = Locations(knowledge_db_dir=os.path.dirname(env.db), private_data_dir=env.data_dir,
                      notes_vault=env.data_dir, health_dir=env.data_dir)
    steps = SimpleNamespace(stores=local_stores, locations=where)
    env.world.mod04.run(built, locs())                      # the build's order: batches, hierarchy, general facts
    hierarchy.run(built, steps)
    env.world.mod11.run(built, locs())
    env.world.mod12.run(built, locs())
    built.commit()
    built.backup(file)
    file.commit()
    file.close()


def test_a_parent_is_set_and_cleared(tree):
    ok(tree.cli("subject", "parent", "beta", "alpha", "--relation", "part-of"))
    assert "no change" in said(tree.cli("subject", "parent", "beta", "alpha"))
    cycle = tree.cli("subject", "parent", "alpha", "beta")
    assert cycle.returncode != 0 and "cycle" in cycle.stderr
    rebuild(tree)
    assert query(tree, "SELECT p.name, s.parent_relation FROM subjects s JOIN subjects p ON p.id = s.parent_id "
                       "WHERE s.name = 'beta'") == [("alpha", "part-of")]
    ok(tree.cli("subject", "parent", "beta", "--none"))
    rebuild(tree)
    assert parent_of(tree, "beta") is None


@pytest.mark.parametrize("args, message", [
    (("beta", "nothing"), "unknown parent"),
    (("nothing", "alpha"), "unknown subject"),
    (("beta", "beta"), "its own parent"),
    (("beta", "alpha", "--relation", "friend"), "must be one of"),
    (("beta",), "--none"),
    (("beta", "alpha", "--none"), "--none"),
])
def test_parent_refusals_change_nothing(tree, args, message):
    before = tree.snapshot(), query(tree, "SELECT * FROM subjects")
    refused = tree.cli("subject", "parent", *args)
    assert refused.returncode != 0 and message in refused.stderr
    assert (tree.snapshot(), query(tree, "SELECT * FROM subjects")) == before


def test_a_private_parent_raises_the_childs_facts_and_is_not_left_by_accident(tree):
    ok(tree.cli("privacy", "tag", "alpha"))
    ok(tree.cli("subject", "parent", "beta", "alpha"))
    if tree.live:
        assert visibility(tree, "Beta fact.") == "private" and "Beta fact." not in normal_statements(tree)
    rebuild(tree)
    before = tree.snapshot(), query(tree, "SELECT * FROM subjects")
    for args in (("beta", "--none"), ("beta", "--none", "--dry-run")):
        refused = tree.cli("subject", "parent", *args)
        assert refused.returncode != 0 and "private" in refused.stderr
    assert (tree.snapshot(), query(tree, "SELECT * FROM subjects")) == before
    ok(tree.cli("privacy", "tag", "beta"))
    ok(tree.cli("subject", "parent", "beta", "--none"))


def test_rename_keeps_facts_and_the_old_name(tree):
    ok(tree.cli("subject", "parent", "beta", "alpha"))
    ok(tree.cli("subject", "rename", "alpha", "first"))
    rebuild(tree)
    add(tree, "Filed by the old name.", "alpha")
    rebuild(tree)
    shown = json.loads(ok(tree.cli("subject", "show", "alpha", "--json")))
    assert shown["name"] == "first" and shown["aliases"] == ["alpha"] and shown["children"] == ["beta"]
    assert subjects_of(tree)["Alpha fact."] == "first" and subjects_of(tree)["Filed by the old name."] == "first"
    if tree.live:
        assert query(tree, "SELECT COUNT(*) FROM subjects WHERE name = 'alpha'") == [(0,)]
    else:
        assert file_entries(tree)["beta"]["parent"] == "first"
    ok(tree.cli("subject", "rename", "first", "alpha"))                        # and back to its own alias
    rebuild(tree)
    assert subjects_of(tree)["Alpha fact."] == "alpha"


@pytest.mark.parametrize("old, new, message", [
    ("nothing", "other", "unknown subject"),
    ("alpha", "beta", "already a subject name"),
    ("alpha", "Not A Slug", "kebab-case"),
])
def test_rename_refusals_change_nothing(tree, old, new, message):
    before = tree.snapshot(), query(tree, "SELECT * FROM subjects")
    refused = tree.cli("subject", "rename", old, new)
    assert refused.returncode != 0 and message in refused.stderr
    assert (tree.snapshot(), query(tree, "SELECT * FROM subjects")) == before


def test_rename_never_drops_a_private_tag(tree):
    ok(tree.cli("privacy", "tag", "alpha"))
    refused = tree.cli("subject", "rename", "alpha", "first")
    assert refused.returncode != 0 and "private" in refused.stderr
    ok(tree.cli("privacy", "tag", "first"))
    ok(tree.cli("subject", "rename", "alpha", "first"))
    add(tree, "Said after the rename.", "alpha")
    assert tree.facts()["Said after the rename."][1] == "private"


def test_a_files_rename_is_refused_when_the_build_could_not_follow_it(world):  # noqa: F811
    env = Env(world, False)
    env.world = world
    world.write("facts_batch1.json", [entry("batch", subject="beta", statement="From a note.")])
    git(env.data_dir, "add", "-A")
    git(env.data_dir, "commit", "-q", "-m", "batch")
    rebuild(env)
    env.files, env.head = env.snapshot(), env.commit()
    refused = env.cli("subject", "rename", "beta", "second")
    assert refused.returncode != 0 and "facts_batch1.json" in refused.stderr
    untouched(env)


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


@pytest.mark.parametrize("tagged", ["middle", "alpha-child"])
def test_merge_never_takes_the_target_out_from_under_a_private_subject(live, tagged):
    """OLD -> X (private) -> INTO: INTO takes OLD's place, so it and what stays under it would leave X."""
    add(live, "Middle fact.", "middle")
    add(live, "Child fact.", "alpha-child")
    ok(live.cli("subject", "parent", "middle", "beta"))
    ok(live.cli("subject", "parent", "alpha", "middle"))
    ok(live.cli("subject", "parent", "alpha-child", "alpha"))
    ok(live.cli("privacy", "tag", "middle"))
    before = query(live, "SELECT * FROM subjects"), subjects_of(live)
    for args in ((), ("--dry-run",)):
        refused = live.cli("subject", "merge", "beta", "alpha", *args)
        assert refused.returncode != 0 and "private" in refused.stderr
    assert (query(live, "SELECT * FROM subjects"), subjects_of(live)) == before
    ok(live.cli("privacy", "tag", "alpha"))
    ok(live.cli("subject", "merge", "beta", "alpha"))


@pytest.mark.parametrize("args", [("parent", "alpha", "--none"), ("parent", "alpha", "beta"),
                                  ("rename", "middle", "other")])
def test_parent_and_rename_keep_descendants_of_a_private_subject_private(live, args):
    add(live, "Middle fact.", "middle")
    ok(live.cli("subject", "parent", "alpha", "middle"))
    ok(live.cli("privacy", "tag", "middle"))
    before = query(live, "SELECT * FROM subjects")
    refused = live.cli("subject", *args)
    assert refused.returncode != 0 and "private" in refused.stderr
    assert query(live, "SELECT * FROM subjects") == before


def normal_path(env):
    return os.path.join(os.path.dirname(env.db), "knowledge-normal.db")


def test_running_a_rule_command_again_applies_what_the_database_missed(live):
    add(live, "Vex came over.")
    ok(live.cli("privacy", "add-keyword", "Other"))                            # builds knowledge-normal.db
    path = os.path.join(live.data_dir, "privacy_rules.json")
    with open(path) as f:
        rules = json.load(f)
    rules["keywords"] = ["other", "vex"]                                       # written, never applied
    with open(path, "w") as f:
        json.dump(rules, f)
    git(live.data_dir, "commit", "-q", "-am", "rule")
    assert visibility(live, "Vex came over.") == "normal"
    ok(live.cli("privacy", "add-keyword", "vex"))
    assert visibility(live, "Vex came over.") == "private"
    assert "Vex came over." not in normal_statements(live)


def test_a_rule_the_database_would_not_take_leaves_no_normal_database_behind(live):
    add(live, "Vex came over.")
    ok(live.cli("privacy", "add-keyword", "Other"))
    assert "Vex came over." in normal_statements(live)
    os.chmod(live.db, 0o444)
    try:
        for _ in range(2):                                                     # the second run finds no change
            failed = live.cli("privacy", "add-keyword", "Vex")
            assert failed.returncode == 3 and "NOT applied" in failed.stderr
            assert not os.path.exists(normal_path(live))
    finally:
        os.chmod(live.db, 0o644)
    ok(live.cli("privacy", "add-keyword", "Vex"))
    assert visibility(live, "Vex came over.") == "private"


def test_a_merge_dry_run_changes_nothing(live):
    before = query(live, "SELECT * FROM subjects"), subjects_of(live)
    assert "dry run: would merge subject beta into alpha" in said(live.cli("subject", "merge", "beta", "alpha", "--dry-run"))
    assert (query(live, "SELECT * FROM subjects"), subjects_of(live)) == before


def test_merge_needs_the_database_to_be_the_truth(world):  # noqa: F811
    env = Env(world, False)
    refused = env.cli("subject", "merge", "beta", "alpha")
    assert refused.returncode != 0 and "source of truth" in refused.stderr
    untouched(env)


@pytest.mark.parametrize("args", [("parent", "alpha", "beta"), ("parent", "alpha", "--none"),
                                  ("parent", "under", "beta")])
def test_a_private_parent_above_a_name_no_file_can_hold_still_counts(live, args):
    add(live, "Under fact.", "under")
    ok(live.cli("privacy", "tag", "gamma"))
    run_sql(live, "INSERT INTO subjects (name, parent_id) SELECT 'Not A Slug', id FROM subjects WHERE name = 'gamma'",
            "UPDATE subjects SET parent_id = (SELECT id FROM subjects WHERE name = 'Not A Slug') WHERE name = 'alpha'",
            "UPDATE subjects SET parent_id = (SELECT id FROM subjects WHERE name = 'alpha') WHERE name = 'under'")
    before = query(live, "SELECT * FROM subjects")
    refused = live.cli("subject", *args)
    assert refused.returncode != 0 and "no change" not in refused.stdout + refused.stderr
    assert query(live, "SELECT * FROM subjects") == before


def test_a_parent_that_would_loop_through_such_a_name_is_refused(live):
    run_sql(live, "INSERT INTO subjects (name, parent_id) SELECT 'Not A Slug', id FROM subjects WHERE name = 'alpha'",
            "UPDATE subjects SET parent_id = (SELECT id FROM subjects WHERE name = 'Not A Slug') WHERE name = 'beta'")
    before = query(live, "SELECT * FROM subjects")
    refused = live.cli("subject", "parent", "alpha", "beta")
    assert refused.returncode != 0 and "cycle" in refused.stderr
    assert query(live, "SELECT * FROM subjects") == before
