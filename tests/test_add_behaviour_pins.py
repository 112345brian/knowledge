"""What the three ways of adding a fact report and commit: a single add, a batch and the memory migration. Written
before adding moved behind `fact_repository_port`."""
import json
import os

import pytest

from knowledge.facts import new_fact
from test_fact_revisions import world, entry  # noqa: F401  (world is a fixture)
from test_review import rw, make_repo, git  # noqa: F401  (rw is a fixture)
from appctx import app


def paths(w):
    return os.path.join(w.env.data_dir, "general_facts.json")


def fact(statement="Fresh.", subject="alpha", **kw):
    return new_fact.NewFact(statement, subject, "low", no_decay=True, recheck_rationale="no decay", **kw)


def record(w, f=None, **kw):
    return app().add_fact.record_fact(f or fact(), data_path=paths(w), db_path="/nonexistent", **kw)


def batch(w, **kw):
    item = {"statement": "Fresh.", "subject": "alpha", "no_decay": True, "recheck_rationale": "no decay"}
    return app().facts_batch.add_facts([item], data_dir=w.env.data_dir, db_path="/nonexistent", **kw)


def migrate(w, tmp_path, **kw):
    project = tmp_path / "memory" / "p1" / "memory"
    project.mkdir(parents=True)
    (project / "likes.md").write_text("---\nname: likes\ndescription: Likes tea.\nmetadata:\n  type: user\n---\nTea.\n")
    return app().migrate_memory.migrate(root=str(tmp_path / "memory"), data_path=paths(w), db_path="/nonexistent", **kw)


def failing_hook(d):
    hook = os.path.join(d, ".git", "hooks", "pre-commit")
    with open(hook, "w") as f:
        f.write("#!/bin/sh\necho nope >&2\nexit 1\n")
    os.chmod(hook, 0o755)


def records(w):
    with open(paths(w)) as f:
        return json.load(f)


def test_each_add_commits_only_the_facts_file(rw, tmp_path):
    w = rw
    w.seed()
    d = make_repo(w)
    one = record(w)
    assert one.ok and one.commit and one.repo and one.message == "add-fact: alpha (low)"
    assert git(d, "log", "-1", "--format=%s") == one.message
    assert git(d, "show", "--name-only", "--format=", "HEAD") == "general_facts.json"
    w.write("general_facts.json", [])
    git(d, "commit", "-q", "-am", "clear")
    many = batch(w)
    assert many.ok and many.commit and git(d, "log", "-1", "--format=%s") == "add-facts: 1 fact(s) (alpha)"
    migrated = migrate(w, tmp_path)
    assert migrated.commit and git(d, "log", "-1", "--format=%s") == "migrate-memory: 1 pending fact"


def test_a_failed_commit_keeps_the_fact_and_reports_it(rw, tmp_path):
    w = rw
    w.seed()
    d = make_repo(w)
    failing_hook(d)
    one = record(w)
    assert one.added.ok and one.commit is None and one.commit_error.startswith("git commit failed: ")
    git(d, "commit", "-q", "--no-verify", "-am", "one")
    w.write("general_facts.json", [])
    git(d, "commit", "-q", "--no-verify", "-am", "clear")
    many = batch(w)
    assert many.commit is None
    assert many.commit_error.startswith(f"the facts ARE in {paths(w)} but are NOT committed: git commit failed: ")
    git(d, "commit", "-q", "--no-verify", "-am", "two")
    migrated = migrate(w, tmp_path)
    assert migrated.commit is None and migrated.commit_error.startswith("git commit failed: ")
    assert len(records(w)) == 2


def test_a_dirty_tree_is_refused_before_anything_is_checked(rw, tmp_path):
    w = rw
    w.seed()
    make_repo(w)
    with open(os.path.join(w.env.data_dir, "stray"), "w") as f:
        f.write("x")
    one = record(w, fact(statement=""))
    assert not one.ok and one.added is None and "uncommitted changes" in one.refused
    assert not batch(w).ok
    assert migrate(w, tmp_path).refused and records(w) == []


def test_outside_a_repository_the_fact_is_written_without_a_commit(rw, tmp_path):
    w = rw
    w.seed()
    one = record(w)
    assert one.ok and one.repo is None and one.commit is None
    many = batch(w)
    assert many.commit is None and not many.saved            # the same statement again
    assert migrate(w, tmp_path).not_in_git


@pytest.mark.parametrize("how", ["record", "batch"])
def test_an_unwritable_facts_file_is_a_result(rw, monkeypatch, how):
    w = rw
    w.seed()
    from knowledge.facts import add_fact_store

    def fail(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(add_fact_store, "atomic_write_json", fail)
    wanted = f"could not write {paths(w)}: disk full"
    if how == "record":
        assert record(w).added.errors == [wanted]
    else:
        assert batch(w).errors == [wanted]
