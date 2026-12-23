"""The CLI and MCP paths as a user runs them (real processes), over the files and over the same data once the database
is marked live. A throwaway config, database and private git repo: never the real ones."""
import json
import os
import sqlite3
import subprocess
import sys

import pytest

from knowledge.database import migration_rules
from knowledge.app import database_facts
from knowledge.curation import database_revision_service
from knowledge.base import paths
from knowledge.base import private_git
from appctx import app
from test_fact_revisions import world, entry  # noqa: F401  (world is a fixture)
from test_private_git import GIT_ENV, git

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Env:
    """The `world` fixture's config and fact files, its database written where the config says, its data under git."""

    def __init__(self, world, live):
        self.live, self.data_dir = live, world.env.data_dir
        self.facts_path = os.path.join(self.data_dir, "general_facts.json")
        self.env = {**os.environ, **GIT_ENV, "KNOWLEDGE_CONFIG": world.env.config}
        world.seed(general=[entry("seed", statement="Seeded.", status="pending", date_added="2026-09-01")])
        git(self.data_dir, "init", "-q")
        git(self.data_dir, "config", "user.name", "Test")
        git(self.data_dir, "config", "user.email", "test@example.com")
        git(self.data_dir, "add", "-A")
        git(self.data_dir, "commit", "-q", "-m", "seed")
        os.makedirs(world.env.db_dir, exist_ok=True)
        self.db = os.path.join(world.env.db_dir, "knowledge.db")
        built, file = world.build(), sqlite3.connect(self.db)
        built.backup(file)
        if live:
            file.execute(f"PRAGMA application_id = {migration_rules.LIVE_APPLICATION_ID}")
        file.commit()
        file.close()
        self.head = self.commit()
        self.files = self.snapshot()

    def commit(self):
        return git(self.data_dir, "rev-parse", "HEAD")

    def tree(self):
        return git(self.data_dir, "status", "--porcelain", "--untracked-files=all")

    def cli(self, *args, stdin=None):
        return subprocess.run([sys.executable, "-m", "knowledge", *args], input=stdin,
                              capture_output=True, text=True, env=self.env, cwd=REPO, timeout=120)

    def mcp(self, *calls):
        text = "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                   "params": {"name": name, "arguments": args}}) + "\n"
                       for i, (name, args) in enumerate(calls))
        r = subprocess.run([sys.executable, os.path.join(REPO, "mcp_server.py")], input=text, capture_output=True,
                           text=True, env=self.env, cwd=REPO, timeout=120)
        return [json.loads(line)["result"] for line in r.stdout.splitlines()]

    def snapshot(self):
        out = {}
        for name in sorted(os.listdir(self.data_dir)):
            path = os.path.join(self.data_dir, name)
            if os.path.isfile(path) and not name.endswith(".lock") and not name.startswith("."):
                with open(path, "rb") as f:
                    out[name] = f.read()
        return out

    def facts(self):
        """{statement: (status, visibility)} in the storage that is the truth."""
        if self.live:
            con = sqlite3.connect(self.db)
            try:
                return {s: (status, vis) for s, status, vis in con.execute("SELECT statement, status, visibility FROM facts")}
            finally:
                con.close()
        from knowledge.facts import revisions_store
        states = revisions_store.load_current(self.data_dir).states
        return {s["statement"]: (s["status"], s["visibility"]) for s in states.values()}

    def key(self, statement):
        if self.live:
            con = sqlite3.connect(self.db)
            try:
                return con.execute("SELECT source_key FROM facts WHERE statement = ?", (statement,)).fetchone()[0]
            finally:
                con.close()
        with open(self.facts_path) as f:
            return next(e["source_key"] for e in json.load(f) if e["statement"] == statement)


def ok(result):
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    return result.stdout


@pytest.fixture(params=[False, True], ids=["files", "live"])
def env(request, world):  # noqa: F811
    return Env(world, request.param)


def untouched(env):
    """The live database is the truth: no file and no commit changes."""
    assert env.snapshot() == env.files and env.commit() == env.head


def check_storage(env):
    if env.live:
        untouched(env)
    else:
        assert env.commit() != env.head and env.tree() == ""


ADD = ("add-fact", "Added by hand.", "--subject", "alpha", "--trust", "low", "--no-decay",
       "--recheck-rationale", "none")


def test_add_and_review(env):
    out = ok(env.cli(*ADD))
    if env.live:
        assert f"Added to {env.db} (2 facts total)." in out and "build" not in out and "Committed" not in out
    else:
        assert "(2 facts total). Run `know build` to rebuild knowledge.db." in out and "Committed " in out
    assert env.facts()["Added by hand."] == ("pending", "private")
    again = env.cli(*ADD)
    assert again.returncode == 1 and "already recorded" in again.stderr

    ok(env.cli("approve", env.key("Added by hand.")))
    assert env.facts()["Added by hand."][0] == "active"
    ok(env.cli("reject", "seed", "--reason", "no"))
    assert env.facts()["Seeded."][0] == "retracted"
    check_storage(env)


def test_batch_and_lifecycle(env):
    batch = json.dumps([{"subject": "alpha", "statement": s, "no_decay": True, "recheck_rationale": "none"}
                        for s in ("One.", "Two.")])
    ok(env.cli("add-facts", stdin=batch))
    one, two = env.key("One."), env.key("Two.")
    ok(env.cli("set-visibility", one, "private", "--reason", "r"))
    ok(env.cli("supersede", one, "--by", two, "--reason", "newer"))
    ok(env.cli("edit", two, "--notes", "noted", "--reason", "r"))
    ok(env.cli("retract", two, "--reason", "gone"))
    facts = env.facts()
    assert facts["One."][0] == "superseded" and facts["Two."][0] == "retracted"
    check_storage(env)


def test_migrate_memory(env, tmp_path):
    project = tmp_path / "memory" / "p1" / "memory"
    project.mkdir(parents=True)
    (project / "n.md").write_text("---\nname: n\ndescription: Likes tea.\nmetadata:\n  type: user\n---\nTea.\n")
    first = env.cli("migrate-memory", "--memory-root", str(tmp_path / "memory"))
    ok(first)
    assert "git" not in first.stderr and len(env.facts()) == 2
    again = ok(env.cli("migrate-memory", "--memory-root", str(tmp_path / "memory")))
    assert "unchanged" in again and len(env.facts()) == 2
    check_storage(env)


def test_mcp_adds_to_the_storage_that_is_the_truth(env):
    args = {"statement": "Said over MCP.", "subject": "alpha", "trust_level": "low", "recheck_by": "2027-01-01",
            "source_quote": "said"}
    added, repeat = env.mcp(("add_fact", args), ("add_fact", args))
    text = added["content"][0]["text"]
    assert added["isError"] is False, text
    if env.live:
        assert "(2 facts in the database)" in text and "commit" not in text and "rebuild" not in text
    else:
        assert "(2 facts in the file)" in text and "Committed " in text
    assert repeat["isError"] is True and "already recorded" in repeat["content"][0]["text"]
    assert env.facts()["Said over MCP."] == ("pending", "private")
    check_storage(env)


@pytest.mark.parametrize("command", [("build",), ("autobuild", "--quiet-seconds", "1")])
def test_a_live_database_is_never_rebuilt(world, command):  # noqa: F811
    env = Env(world, live=True)
    ok(env.cli(*ADD))
    r = env.cli(*command)
    assert "source of truth" in r.stdout + r.stderr, (r.returncode, r.stdout, r.stderr)
    assert env.facts()["Added by hand."] and len(env.facts()) == 2


def test_reads_that_decide_come_from_the_storage_that_is_written(tmp_path, world):  # noqa: F811
    """A live database is read back at once: nothing here is ever built again."""
    env = Env(world, live=True)
    ok(env.cli(*ADD))
    listed = json.loads(ok(env.cli("review-pending", "--json")))
    assert {r["statement"] for r in listed} == {"Seeded.", "Added by hand."}
    view = app().review.pending_view(env.db, env.data_dir)
    assert view["error"] is None and view["missing_from_snapshot"] == 0 and len(view["facts"]) == 2
    item = {"subject": "alpha", "statement": "Added by hand.", "no_decay": True, "recheck_rationale": "r"}
    dry = json.loads(ok(env.cli("add-facts", "--dry-run", "--json", stdin=json.dumps([item]))))
    assert [i["outcome"] for i in dry["items"]] == ["duplicate"], dry
    number = str(next(r["id"] for r in listed if r["statement"] == "Added by hand."))
    out = env.cli("approve", number)
    assert ok(out) and "rebuil" not in out.stdout + out.stderr and "git" not in out.stderr
    out = env.cli("approve", "--all")
    assert ok(out) and env.facts() == {"Seeded.": ("active", "private"), "Added by hand.": ("active", "private")}
    assert app().review.pending_view(env.db, env.data_dir)["facts"] == []
    assert not app().review.current_states("/nowhere")["seed"]["status"] == "pending"     # not the files'
    untouched(env)


@pytest.mark.parametrize("state, live", [("missing", False), ("built", False), ("marked", True), ("unreadable", True)])
def test_which_storage_a_database_gives(world, state, live):  # noqa: F811
    """Unreadable counts as live: it may be the truth, so the files must not be written instead."""
    env = Env(world, live=state == "marked")
    if state == "missing":
        os.remove(env.db)
    elif state == "unreadable":
        os.remove(env.db)
        os.mkdir(env.db)
    repository = database_facts.ConfiguredFactRepositories(paths.load(), private_git).open(env.data_dir)
    assert isinstance(repository, database_revision_service.PublishedFactRepository) == live
    if state == "unreadable":
        assert not repository.load().ok and not repository.get("seed").ok
