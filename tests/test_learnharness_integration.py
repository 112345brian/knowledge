"""The optional LearnHarness build and bridge use only synthetic Knowledge stores in tests."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import zipfile

import pytest

from knowledge.app import leak_test, normal_db
from knowledge.build import local_buildfiles
from knowledge.database import migration_rules
from knowledge.facts import revisions_store
from knowledge.privacy import privacy
from test_private_git import GitEnv


REPO = Path(__file__).resolve().parents[1]
INTEGRATION = REPO / "integrations" / "learnharness"
BUILDER = INTEGRATION / "build.py"
HELPER = INTEGRATION / "plugin" / "assets" / "knowledge_bridge.py"
FILES = {"manifest.json", "backend.cjs", "assets/knowledge_bridge.py"}


def _run(script, *args, env=None, input=None):
    return subprocess.run([sys.executable, str(script), *map(str, args)], cwd=REPO,
                          env=env, input=input, capture_output=True, text=True, timeout=60)


@pytest.fixture
def store(tmp_path):
    env = GitEnv(tmp_path)
    full = leak_test.build_fixture(local_buildfiles, str(tmp_path))
    shutil.copyfile(full, env.db)
    rules = privacy.Rules(subject_tags={leak_test.MARKERS["private subject name"]: "private"},
                          keywords=(leak_test.MARKERS["rules-file name in untagged subject"].split()[0].lower(),))
    normal_db.build_normal_atomic(local_buildfiles, env.db, env.db_dir, rules)
    return env


def _call(store, action, arguments=None, mode="normal"):
    request = {"action": action, "arguments": arguments or {}, "chat_id": "synthetic-lesson"}
    result = _run(HELPER, REPO, env={**store.env, "KNOWLEDGE_MCP_MODE": mode}, input=json.dumps(request))
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_build_is_reproducible_and_contains_only_runtime_files(tmp_path):
    first, second = tmp_path / "first.zip", tmp_path / "second.zip"
    env = {**os.environ, "KNOWLEDGE_CONFIG": str(tmp_path / "does-not-exist.toml")}
    for target in (first, second):
        result = _run(BUILDER, "build", "--output", target, env=env)
        assert result.returncode == 0, result.stderr
    assert first.read_bytes() == second.read_bytes()
    with zipfile.ZipFile(first) as archive:
        assert set(archive.namelist()) == {f"knowledge-bridge/dist/{name}" for name in FILES}
        assert json.loads(archive.read("knowledge-bridge/dist/manifest.json"))["id"] == "knowledge-bridge"


def test_install_uses_machine_config_and_preserves_plugin_data(tmp_path, store):
    profile = tmp_path / "learnharness-profile"
    profile.mkdir()
    for run in range(2):
        result = _run(BUILDER, "install", "--learning-data", profile, env=store.env)
        assert result.returncode == 0, result.stderr
        plugin = profile / "plugins" / "knowledge-bridge"
        config = json.loads((plugin / "data" / "config.json").read_text())
        assert config["project"] == str(REPO.resolve())
        assert config["knowledge_config"] == str(Path(store.config).absolute())
        assert {str(path.relative_to(plugin / "dist")).replace(os.sep, "/")
                for path in (plugin / "dist").rglob("*") if path.is_file()} == FILES
        sentinel = plugin / "data" / "preserve.txt"
        if run == 0:
            sentinel.write_text("keep")
            (plugin / "dist" / "stale.js").write_text("old")
        else:
            assert sentinel.read_text() == "keep"
            assert not (plugin / "dist" / "stale.js").exists()
    assert not Path(store.facts).exists()


def test_search_citations_and_normal_only_boundary(store):
    assert _call(store, "check")["result"]["normal_active_facts"] == 2
    rows = _call(store, "search", {"terms": "creatine"})["result"]
    assert rows[0]["source_key"] == "k-normal-1"
    fact = _call(store, "get_fact", {"source_key": "k-normal-1"})["result"]
    assert fact["sources"][0]["citekey"] == "pub2020" and fact["sources"][0]["quote"] == "public quote about creatine"
    assert _call(store, "get_fact", {"source_key": "k-priv-1"}) == {"ok": True, "result": None}
    assert _call(store, "get_fact", {"source_key": "k-floor-1"}, mode="private") == {"ok": True, "result": None}
    assert {row["name"] for row in _call(store, "subjects")["result"]} == {"nutrition", "sleep"}
    assert not _call(store, "search", {"terms": "creatine"}, mode="off")["ok"]
    assert not _call(store, "search", {"terms": '"unclosed'})["ok"]
    # Never fall back to the full database if the normal projection is absent.
    (Path(store.db_dir) / "knowledge-normal.db").unlink()
    assert not _call(store, "search", {"terms": "creatine"})["ok"]


CANDIDATE = {
    "statement": "The synthetic nutrition fixture labels its sample A.",
    "subject": "nutrition", "trust_level": "medium", "trust_rationale": "Synthetic example.",
    "source_quote": "The synthetic nutrition fixture labels its sample A.",
    "source_description": "Synthetic sample document", "source_url": "https://example.org/fixture",
    "source_locator": "page 7",
    "no_decay": True, "recheck_rationale": "A fixed fixture definition.",
    "visibility": "normal", "is_personal": False, "is_original_claim": False,
}


@pytest.mark.parametrize("live", [False, True], ids=["files", "live-db"])
def test_submissions_enter_the_existing_review_queue_and_never_autoapprove(store, live):
    if live:
        with sqlite3.connect(store.db) as db:
            db.execute(f"PRAGMA application_id = {migration_rules.LIVE_APPLICATION_ID}")
    result = _call(store, "submit", CANDIDATE)
    assert result["ok"] and result["result"]["status"] == "pending review", result
    if live:
        with sqlite3.connect(store.db) as db:
            row = db.execute("SELECT status, visibility, captured_via, session_id, notes FROM facts WHERE statement = ?",
                             (CANDIDATE["statement"],)).fetchone()
        assert row[:4] == ("pending", "normal", "mcp", "learnharness:synthetic-lesson")
        assert CANDIDATE["source_url"] in row[4] and CANDIDATE["source_locator"] in row[4]
        assert not Path(store.facts).exists()
    else:
        entry, = store.entries()
        assert (entry["status"], entry["visibility"], entry["captured_via"], entry["session_id"]) == (
            "pending", "normal", "mcp", "learnharness:synthetic-lesson")
        assert CANDIDATE["source_url"] in entry["notes"] and CANDIDATE["source_locator"] in entry["notes"]
        assert store.status() == "" and store.log()[0].startswith("add-fact:")
    assert not _call(store, "submit", CANDIDATE)["ok"]
    # The existing reviewer can see or approve the pending candidate; file-based
    # listing depends on the next rebuild, but decisions use the current event log.
    if live:
        reviewed = subprocess.run([sys.executable, "-m", "knowledge", "review-pending", "--json"],
                                  cwd=REPO, env=store.env, capture_output=True, text=True, timeout=60)
        assert reviewed.returncode == 0, reviewed.stderr
        assert any(row["statement"] == CANDIDATE["statement"] for row in json.loads(reviewed.stdout))
    else:
        approved = subprocess.run([sys.executable, "-m", "knowledge", "approve", entry["source_key"], "--json"],
                                  cwd=REPO, env=store.env, capture_output=True, text=True, timeout=60)
        assert approved.returncode == 0, approved.stderr
        assert json.loads(approved.stdout)["items"][0]["outcome"] == "approved"
        assert revisions_store.load_current(store.data_dir).states[entry["source_key"]]["status"] == "active"
    # An off-mode request cannot write, and personal content stays private even if normal is requested.
    personal = {**CANDIDATE, "statement": "Synthetic learner prefers sample B.", "is_personal": True}
    assert not _call(store, "submit", personal, mode="off")["ok"]
    assert _call(store, "submit", personal)["ok"]
    if live:
        with sqlite3.connect(store.db) as db:
            assert db.execute("SELECT status, visibility FROM facts WHERE statement = ?", (personal["statement"],)).fetchone() == ("pending", "private")
    else:
        assert store.entries()[-1]["status"] == "pending" and store.entries()[-1]["visibility"] == "private"
