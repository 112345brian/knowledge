"""A single add refuses a fact that is already in the facts file (same subject and statement).

Search shows neither pending facts nor, in normal mode, private ones, so a caller cannot see a repeat coming: the
write has to catch it. The refusal is an ordinary `ok=False` with an error, which every caller of `record_fact`
already reports. `append_fact` alone (migrate-memory, which identifies facts by file key) still accepts a repeat.
"""
import concurrent.futures
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from knowledge.facts import new_fact  # noqa: E402
from appctx import app  # noqa: E402
from test_mcp_server import FACT, lines, run_server  # noqa: E402
from test_private_git import GitEnv  # noqa: E402


def nf(statement="Water is wet.", subject="x", **kw):
    return new_fact.NewFact(statement, subject, "low", no_decay=True, recheck_rationale="r", **kw)


@pytest.fixture
def rec(tmp_path):
    """record_fact against a facts file outside any git repo."""
    path = tmp_path / "facts.json"

    def go(fact):
        return app().add_fact.record_fact(fact, data_path=str(path), db_path=str(tmp_path / "none.db"))
    go.path = path
    return go


# ---------------------------------------------------------------- each caller

def test_the_cli_refuses_a_repeat_with_exit_1_and_names_the_recorded_fact(tmp_path):
    g = GitEnv(tmp_path)
    assert g.add("Oil every 5000 km.").returncode == 0
    head, before, key = g.head(), g.raw(), g.entries()[0]["source_key"]
    r = g.add("  oil   every 5000 KM. ")
    assert r.returncode == 1 and "Added" not in r.stdout
    assert f"already recorded as {key}" in r.stderr and f"know edit {key}" in r.stderr
    assert g.head() == head and g.raw() == before and g.status() == ""


def test_the_mcp_server_refuses_a_repeat_as_a_tool_error_and_writes_nothing(tmp_path):
    g = GitEnv(tmp_path)
    call = {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "add_fact", "arguments": FACT}}
    r = run_server(g, lines({**call, "id": 1}, {**call, "id": 2}))
    first, second = [json.loads(line)["result"] for line in r.stdout.splitlines()]
    assert first["isError"] is False
    text = second["content"][0]["text"]
    assert second["isError"] is True and "nothing was written" in text and "already recorded as f-" in text
    assert len(g.entries()) == 1 and len(g.log()) == 2 and g.status() == ""      # init + one fact


def test_append_fact_alone_still_accepts_a_repeat_for_migrate_memory(tmp_path):
    # Two memory files may cut down to one statement while their notes differ; their keys tell them apart.
    path = str(tmp_path / "f.json")
    for key in ("mm-a", "mm-b"):
        assert app().add_fact.append_fact(nf(source_key=key), data_path=path, db_path=str(tmp_path / "none.db")).ok
    assert [e["source_key"] for e in json.load(open(path))] == ["mm-a", "mm-b"]


# ---------------------------------------------------------------- what counts as a repeat

def test_same_statement_under_another_subject_and_a_different_statement_are_not_repeats(rec):
    assert [rec(f).ok for f in (nf(), nf(subject="y"), nf("Water is wet"))] == [True] * 3


@pytest.mark.parametrize("again", ["water is WET.", " Water\tis\nwet. "])
def test_case_and_spacing_do_not_make_a_new_fact(rec, again):
    assert rec(nf()).ok
    out = rec(nf(again))
    assert not out.ok and out.refused is None and out.commit is None and len(json.loads(rec.path.read_text())) == 1


def test_unicode_composition_does_not_make_a_new_fact_and_a_nul_does(rec):
    assert rec(nf("Caf\u00e9.")).ok and not rec(nf("Cafe\u0301.")).ok and rec(nf("Caf\u00e9\x00.")).ok


def test_a_repeat_of_an_entry_without_a_key_is_refused_without_naming_one(rec):
    rec.path.write_text(json.dumps([None, "junk", {"statement": None, "subject": "x"}, {"subject": "x"},
                                    {"statement": "Water is wet.", "subject": "x"}]))
    out = rec(nf())
    assert not out.ok and "already recorded" in out.added.errors[0] and "None" not in out.added.errors[0]


def test_the_error_names_no_other_text_of_the_recorded_fact(rec):
    # In normal mode the recorded fact may be private: only its key is given, never its notes or quote.
    assert rec(nf(notes="hidden note", source_quote="hidden quote", captured_via="cli")).ok
    assert "hidden" not in " ".join(rec(nf()).added.errors)


def test_concurrent_adds_of_one_fact_store_it_once(rec):
    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        oks = [f.result().ok for f in [ex.submit(rec, nf()) for _ in range(8)]]
    assert oks.count(True) == 1 and len(json.loads(rec.path.read_text())) == 1
