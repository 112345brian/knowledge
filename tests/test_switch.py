"""`know db switch`, run as real processes on a synthetic world (tests/pipeline_world.py): what a dry run
leaves behind, what the switch installs, that every write path still works on the switched database, and that a
missing or damaged one is refused instead of replaced by the files."""
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from knowledge.database import audit_rules  # noqa: E402
from knowledge.database import migration_rules
from pipeline_world import build_world  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True,
                          env={**os.environ, **GIT_ENV}).stdout.strip()


class World:
    def __init__(self, root):
        env = build_world(root)
        self.env = {**os.environ, **GIT_ENV, **env}
        self.env.pop("KNOWLEDGE_FROZEN_NOW", None)
        self.data = os.path.join(str(root), "data")
        self.dbdir = os.path.join(str(root), "db")
        self.db = os.path.join(self.dbdir, "knowledge.db")
        self.normal = os.path.join(self.dbdir, "knowledge-normal.db")
        git(self.data, "init", "-q")
        git(self.data, "config", "user.name", "Test")
        git(self.data, "config", "user.email", "test@example.com")
        git(self.data, "add", "-A")
        git(self.data, "commit", "-q", "-m", "seed")
        self.markers = (os.path.join(self.data, "source_of_truth.json"), self.db + ".source-of-truth")

    def cli(self, *args, script="knowledge"):
        return subprocess.run([sys.executable, "-m", script, *args], capture_output=True, text=True,
                              env=self.env, cwd=REPO, timeout=240, stdin=subprocess.DEVNULL)

    def ok(self, *args, script="knowledge"):
        r = self.cli(*args, script=script)
        assert r.returncode == 0, f"{args}: {r.stdout}\n{r.stderr}"
        return r.stdout

    def rows(self, sql, *args):
        con = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def data_files(self):
        out = {}
        for name in sorted(os.listdir(self.data)):
            path = os.path.join(self.data, name)
            if os.path.isfile(path) and name != "source_of_truth.json":
                with open(path, "rb") as f:
                    out[name] = f.read()
        return out

    def listing(self):
        return sorted(os.path.relpath(os.path.join(d, f), self.dbdir) for d, _, fs in os.walk(self.dbdir) for f in fs)

    def digest(self):
        with open(self.db, "rb") as f:
            return f.read()


@pytest.fixture
def built(tmp_path):
    world = World(tmp_path)
    world.ok(script="knowledge.app.build")
    return world


@pytest.fixture
def switched(built):
    built.out = built.ok("db", "switch")
    return built


def test_a_dry_run_reports_and_changes_nothing(built):
    before, listing, head = built.digest(), built.listing(), git(built.data, "rev-parse", "HEAD")
    out = built.ok("db", "switch", "--dry-run")
    assert "dry run" in out and head in out
    assert built.digest() == before and built.listing() == listing
    assert git(built.data, "rev-parse", "HEAD") == head and not any(map(os.path.exists, built.markers))


def test_the_switch_installs_the_live_tables_marks_the_database_and_keeps_both_copies(built):
    before, head = built.digest(), git(built.data, "rev-parse", "HEAD")
    built.ok("db", "switch")
    assert built.rows("PRAGMA application_id") == [(migration_rules.LIVE_APPLICATION_ID,)]
    triggers = {r[0] for r in built.rows("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    present = {r[0] for r in built.rows("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert set(audit_rules.trigger_names([t for t in audit_rules.AUDITED_TABLES if t in present])) <= triggers
    assert "fact_revisions_no_delete" in triggers
    for marker in built.markers:
        with open(marker, encoding="utf-8") as f:
            assert json.load(f)["data_commit"] == head
    assert git(built.data, "status", "--porcelain", "--untracked-files=all") == ""
    kept = os.listdir(os.path.join(built.dbdir, "snapshots"))
    previous = [n for n in kept if n.startswith("before-switch-")]
    assert len(previous) == 1 and any(n.startswith("after-switch-") for n in kept)
    with sqlite3.connect(os.path.join(built.dbdir, "snapshots", previous[0])) as old:
        assert old.execute("PRAGMA application_id").fetchone() == (0,)
    assert before and os.path.exists(built.normal)


def test_the_switch_builds_afresh_and_never_reuses_the_old_database(built):
    with closing(sqlite3.connect(built.db)) as con, con:
        con.execute("UPDATE facts SET statement = 'edited in the old database'")
    built.ok("db", "switch")
    assert built.rows("SELECT COUNT(*) FROM facts WHERE statement = 'edited in the old database'") == [(0,)]


@pytest.mark.parametrize("break_it", ["dirty", "no-git", "bad-rules"])
def test_a_refused_switch_changes_nothing(built, break_it):
    if break_it == "dirty":
        with open(os.path.join(built.data, "stray.txt"), "w") as f:
            f.write("x")
    elif break_it == "no-git":
        os.rename(os.path.join(built.data, ".git"), os.path.join(built.dbdir, "..", "gitdir"))
    else:
        with open(os.path.join(built.data, "privacy_rules.json"), "w") as f:
            f.write("{")
        git(built.data, "add", "-A")
        git(built.data, "commit", "-q", "-m", "break the rules")
    before, listing = built.digest(), built.listing()
    r = built.cli("db", "switch")
    assert r.returncode == 1 and "Traceback" not in r.stderr, r.stderr
    assert built.digest() == before and built.listing() == listing and not any(map(os.path.exists, built.markers))


def test_switching_twice_is_refused_and_a_lost_marker_is_written_again(switched):
    r = switched.cli("db", "switch")
    assert r.returncode == 1 and "already" in r.stderr
    with open(switched.markers[0], encoding="utf-8") as f:
        record = f.read()
    for marker in (switched.markers[1], switched.markers[0]):
        os.remove(marker)
        assert "missing markers" in switched.ok("db", "switch")
        for path in switched.markers:
            with open(path, encoding="utf-8") as f:
                assert f.read() == record
    assert git(switched.data, "status", "--porcelain", "--untracked-files=all") == ""


@pytest.mark.parametrize("damage", ["missing", "truncated", "header", "unmarked-copy"])
def test_a_missing_or_damaged_database_is_refused_and_never_replaced_by_the_files(switched, damage):
    if damage == "missing":
        os.remove(switched.db)
    elif damage == "truncated":
        with open(switched.db, "r+b") as f:
            f.truncate(40)
    elif damage == "header":
        with open(switched.db, "r+b") as f:
            f.write(b"not a database at all")
    else:
        with sqlite3.connect(switched.db) as con:
            con.execute("PRAGMA application_id = 0")
    files = switched.data_files()
    state = switched.digest() if os.path.exists(switched.db) else None
    attempts = [("add-fact", "A new claim.", "--subject", "topic-a", "--trust", "low", "--not-personal", "--no-decay",
                 "--recheck-rationale", "r"), ("retract", "p-1", "--reason", "r"), ("subjects",),
                ("db", "switch"), ("db", "switch", "--dry-run"), ("db", "refresh")]
    for args in attempts:
        r = switched.cli(*args)
        assert r.returncode != 0 or args == ("subjects",), (args, r.stdout)
        assert "Traceback" not in r.stderr, (args, r.stderr)
    build = switched.cli(script="knowledge.app.build")
    assert build.returncode != 0 and "Traceback" not in build.stderr, build.stderr
    assert switched.data_files() == files
    assert (switched.digest() if os.path.exists(switched.db) else None) == state


def test_every_write_path_works_on_the_switched_database_and_is_audited(switched):
    files = switched.data_files()
    add = ("--subject", "topic-a", "--trust", "low", "--not-personal", "--no-decay", "--recheck-rationale", "r")
    switched.ok("add-fact", "A claim added after the switch.", *add)
    switched.ok("add-fact", "Its replacement.", *add)
    new = dict(switched.rows("SELECT statement, source_key FROM facts WHERE statement IN "
                             "('A claim added after the switch.', 'Its replacement.')"))
    old_key, new_key = new["A claim added after the switch."], new["Its replacement."]
    switched.ok("approve", old_key, new_key)
    switched.ok("set-visibility", new_key, "private", "--reason", "r")
    switched.ok("set-visibility", new_key, "normal", "--reason", "r")
    switched.ok("supersede", old_key, "--by", new_key, "--reason", "r")
    switched.ok("retract", new_key, "--reason", "r")
    switched.ok("privacy", "add-keyword", "replacement")
    switched.ok("subject", "rename", "topic-b", "topic-renamed")
    switched.ok("db", "refresh")
    switched.ok("db", "snapshot")
    assert switched.rows("SELECT visibility FROM facts WHERE source_key = ?", new_key) == [("private",)]
    assert {r[0] for r in switched.rows("SELECT DISTINCT via FROM audit_log")} - {"unknown"}
    assert switched.rows("SELECT COUNT(*) FROM audit_log WHERE via = 'unknown'") == [(0,)]
    assert switched.rows("SELECT COUNT(*) FROM audit_context") == [(0,)]
    with sqlite3.connect(f"file:{switched.normal}?mode=ro", uri=True) as con:
        assert con.execute("SELECT COUNT(*) FROM facts WHERE statement = 'Its replacement.'").fetchone() == (0,)
    after = switched.data_files()
    assert {n for n in after if after[n] != files.get(n)} <= {"privacy_rules.json"}


def test_the_normal_database_built_by_hand_uses_the_switched_databases_private_entities(switched, tmp_path):
    switched.ok("add-fact", "Zorblat Ltd makes widgets.", "--subject", "topic-a", "--trust", "low", "--not-personal",
                "--no-decay", "--recheck-rationale", "r", "--visibility", "normal")
    switched.ok("approve", "--all")
    switched.ok("entity", "add", "Zorblat Ltd", "--type", "organization", "--private")
    out = tmp_path / "out"
    out.mkdir()
    switched.ok(switched.db, str(out), script="knowledge.app.normal_db")
    with sqlite3.connect(out / "knowledge-normal.db") as con:
        assert con.execute("SELECT COUNT(*) FROM facts WHERE statement LIKE '%Zorblat%'").fetchone() == (0,)


def test_the_copy_the_switch_kept_restores_a_lost_database(switched):
    kept = os.path.join(switched.dbdir, "snapshots")
    copy = [os.path.join(kept, n) for n in os.listdir(kept) if n.startswith("after-switch-")][0]
    os.remove(switched.db)
    switched.ok("db", "restore", "--from", copy, "--into", switched.db)
    switched.ok("add-fact", "Written after the restore.", "--subject", "topic-a", "--trust", "low", "--not-personal",
                "--no-decay", "--recheck-rationale", "r")
    assert switched.rows("SELECT COUNT(*) FROM facts WHERE statement = 'Written after the restore.'") == [(1,)]


@pytest.mark.parametrize("published", [False, True])
def test_a_switch_that_died_around_publishing_is_loud_or_live_and_a_rerun_finishes_it(switched, published):
    os.remove(switched.markers[0])
    with open(switched.markers[1], "w") as f:
        json.dump({"pending": True, "data_commit": "abc"}, f)
    git(switched.data, "commit", "-qam", "drop the marker")
    if not published:
        with closing(sqlite3.connect(switched.db)) as con, con:
            con.execute("PRAGMA application_id = 0")
        r = switched.cli("retract", "p-1", "--reason", "r")
        assert r.returncode == 1 and "db switch" in r.stderr, r.stderr
        switched.ok("db", "switch")
    else:
        assert "missing markers" in switched.ok("db", "switch")
    for path in switched.markers:
        with open(path, encoding="utf-8") as f:
            assert "pending" not in json.load(f)
    assert switched.rows("PRAGMA application_id") == [(migration_rules.LIVE_APPLICATION_ID,)]


@pytest.mark.parametrize("args", [("subjects",), ("facts",), ("search", "claim"), ("show", "1"), ("history", "1"),
                                  ("build-info",), ("audit-claims",), ("audit-sources",), ("review-pending",),
                                  ("entity", "list"), ("subject", "list"), ("source", "ids", "alpha2020")])
def test_an_empty_database_is_a_message_on_every_read(tmp_path, args):
    world = World(tmp_path)
    open(world.db, "w").close()
    r = world.cli(*args)
    assert "Traceback" not in r.stderr, r.stderr
