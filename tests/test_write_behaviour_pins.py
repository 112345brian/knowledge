"""What each review and lifecycle operation reports and stores: commit messages, a failed commit, an unreadable log,
and how the privacy rules bear on a save. Written against the file storage before loading, saving and committing
moved behind `fact_repository_port`."""
import json
import os

import pytest

from test_fact_revisions import world, entry, T1, T2, T3  # noqa: F401  (world is a fixture)
from test_review import rw, make_repo, git, pend  # noqa: F401  (rw is a fixture)
from test_lifecycle import lw  # noqa: F401  (fixture)
from appctx import app, fixed_clock


def seed(w, **a):
    w.seed(general=[entry("a", statement="A.", visibility="normal", **a), entry("b", statement="B."),
                    pend("p", visibility="normal")])


def run(name, **kw):
    a = app(clock=fixed_clock(T3))
    return {"approve": lambda: a.review.approve("p", **kw),
            "reject": lambda: a.review.reject("p", "why", **kw),
            "retract": lambda: a.lifecycle.retract("a", "why", **kw),
            "supersede": lambda: a.lifecycle.supersede("a", "b", "why", **kw),
            "set_visibility": lambda: a.lifecycle.set_visibility("a", "private", "why", **kw),
            "edit_fact": lambda: a.lifecycle.edit_fact("a", "why", statement="Reworded.", **kw)}[name]()


MESSAGES = {"approve": "approve: 1 fact(s) (p)", "reject": "reject: 1 fact(s) (p)", "retract": "retract: a",
            "supersede": "supersede: a", "set_visibility": "set-visibility: a private", "edit_fact": "edit: a (statement)"}
NOT_COMMITTED = {name: "the revision IS in {log} but is NOT committed: " for name in MESSAGES}
NOT_COMMITTED["approve"] = NOT_COMMITTED["reject"] = "the revisions ARE in {log} but are NOT committed: "


@pytest.mark.parametrize("name", sorted(MESSAGES))
def test_each_operation_commits_the_log_with_its_message(lw, name):
    w = lw
    seed(w)
    d = make_repo(w)
    result = run(name, data_dir=d)
    assert result.ok and result.commit
    assert git(d, "log", "-1", "--format=%s") == MESSAGES[name]
    assert git(d, "show", "--name-only", "--format=", "HEAD") == "fact_revisions.jsonl"


@pytest.mark.parametrize("name", sorted(MESSAGES))
def test_a_failed_commit_keeps_the_revision_and_says_so(lw, name):
    w = lw
    seed(w)
    d = make_repo(w)
    hook = os.path.join(d, ".git", "hooks", "pre-commit")
    with open(hook, "w") as f:
        f.write("#!/bin/sh\necho nope >&2\nexit 1\n")
    os.chmod(hook, 0o755)
    result = run(name, data_dir=d)
    assert not result.ok and result.commit is None
    assert result.commit_error.startswith(NOT_COMMITTED[name].format(log=w.log))
    assert "nope" in result.commit_error
    assert len(w.log_lines()) == 1


@pytest.mark.parametrize("name", sorted(MESSAGES))
def test_an_unreadable_log_is_a_result_and_nothing_is_written(lw, name):
    w = lw
    seed(w)
    with open(w.log, "w") as f:
        f.write("not json\n")
    result = run(name, data_dir=w.env.data_dir, commit=False)
    assert not result.ok
    errors = result.errors
    assert errors and "fact_revisions.jsonl:1" in errors[0]
    assert w.log_lines() == ["not json"]


@pytest.mark.parametrize("name", sorted(MESSAGES))
def test_a_fact_id_needs_a_database(lw, name):
    w = lw
    seed(w)
    a = app(clock=fixed_clock(T3))
    result = a.lifecycle.retract(1, "why", data_dir=w.env.data_dir, commit=False)
    assert not result.ok and "need a database" in result.reason


def rules(w, text):
    with open(os.path.join(w.env.data_dir, "privacy_rules.json"), "w") as f:
        f.write(text)


@pytest.mark.parametrize("name", ["approve", "reject", "retract", "supersede"])
def test_a_status_change_stores_a_rule_tripping_fact_as_private(lw, name):
    w = lw
    w.seed(general=[entry("a", statement="My zebra.", visibility="normal"), entry("b", statement="B."),
                    pend("p", "A zebra.", visibility="normal")])
    rules(w, json.dumps({"version": 1, "keywords": ["zebra"]}))
    result = run(name, data_dir=w.env.data_dir, commit=False)
    assert result.ok
    assert json.loads(w.log_lines()[-1])["visibility"] == "private"


@pytest.mark.parametrize("name", sorted(MESSAGES))
def test_a_broken_rules_file_stops_every_save(lw, name):
    w = lw
    seed(w)
    rules(w, "{broken")
    result = run(name, data_dir=w.env.data_dir, commit=False)
    assert not result.ok
    assert not os.path.exists(w.log)


def test_a_fact_under_a_private_subject_is_saved_private(lw):
    w = lw
    seed(w)
    rules(w, json.dumps({"version": 1, "subject_tags": {"health": "private"}}))
    with open(os.path.join(w.env.data_dir, "subjects.json"), "w") as f:
        json.dump({"version": 1, "subjects": [{"name": "health"}, {"name": "alpha", "parent": "health"}]}, f)
    assert run("retract", data_dir=w.env.data_dir, commit=False).ok
    assert json.loads(w.log_lines()[-1])["visibility"] == "private"


def test_a_broken_subjects_file_stops_a_save(lw):
    w = lw
    seed(w)
    with open(os.path.join(w.env.data_dir, "subjects.json"), "w") as f:
        f.write("{broken")
    assert not run("retract", data_dir=w.env.data_dir, commit=False).ok
    assert not os.path.exists(w.log)


def test_edit_with_a_broken_rules_file_keeps_the_callers_ref(lw):
    w = lw
    seed(w)
    db = w.build()
    fact_id = db.execute("SELECT id FROM facts WHERE source_key = 'a'").fetchone()[0]
    rules(w, "{broken")
    result = app().lifecycle.edit_fact(fact_id, "why", statement="New.", data_dir=w.env.data_dir, commit=False, db=db)
    assert not result.ok and (result.ref, result.source_key) == (str(fact_id), "a")
