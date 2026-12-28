"""Correcting a garbled source quote: `source_quote` is a field a revision can change, so `know edit --source-quote` and
the review page can fix one with its history kept. A log written before revisions carried the quote must keep loading, and
a line with no quote says nothing about it, so the fact keeps the quote it had."""
import json
import os
import subprocess
import sys

import pytest

from appctx import app
from test_fact_revisions import world, entry, T1, T2, T3  # noqa: F401  (world is a fixture)
from test_inbox import act, ib, call  # noqa: F401  (ib is a fixture)
from test_lifecycle import KNOWLEDGE, lw, kw  # noqa: F401  (lw is a fixture)
from test_review import make_repo, pend, rw  # noqa: F401  (rw is a fixture)

GARBLED, CLEAN = "rose (p &lt; 0.001)", "rose (p < 0.001)"


def old_line(key, revision, at, **over):
    """A log line as written before revisions carried the quote."""
    rec = {"source_key": key, "revision": revision, "changed_at": at, "changed_via": "cli", "session_id": None,
           "change_reason": "because", "statement": "Changed.", "trust_level": "low", "trust_rationale": None,
           "status": "active", "visibility": "private", "superseded_by": None, "recheck_by": None,
           "recheck_rationale": "no decay", "freshness": "no-decay", "kind": "unclassified", "valid_from": None,
           "valid_to": None, "applies_to": None, "notes": None, **over}
    return json.dumps(rec) + "\n"


def seed(w, **over):
    w.seed(general=[pend("p1", "Plain one.", date_added=T1, source_quote=GARBLED, **over)])


def edit(w, quote, ref="p1", **over):
    return app().lifecycle.edit_fact(ref, "quote was garbled", source_quote=quote, **{**kw(w), **over})


def quotes(con):
    return [r[0] for r in con.execute("SELECT source_quote FROM fact_revisions ORDER BY revision")]


# ---------------------------------------------------------------- the edit

def test_a_corrected_quote_reaches_the_fact_and_the_old_one_stays_in_history(lw):
    seed(lw)
    before = open(lw.env.facts).read()
    res = edit(lw, "  " + CLEAN + " ")
    assert res.ok and res.outcome == "changed", res.errors
    assert open(lw.env.facts).read() == before, "an entry is never edited"
    con = lw.build()
    assert tuple(con.execute("SELECT source_quote, status, statement FROM facts").fetchone()) == (CLEAN, "pending", "Plain one.")
    assert quotes(con) == [GARBLED, CLEAN]


@pytest.mark.parametrize("blank", ["", "  ", "\n"])
def test_a_quote_cannot_be_blanked(lw, blank):
    seed(lw)
    res = edit(lw, blank)
    assert not res.ok and "must not be blank" in res.errors[0] and not os.path.exists(lw.log)


@pytest.mark.parametrize("sent", [CLEAN, GARBLED])   # the codes are undone before the comparison
def test_the_same_quote_writes_nothing(lw, sent):
    lw.seed(general=[pend("p1", "Plain one.", date_added=T1, source_quote=CLEAN)])
    assert edit(lw, sent).errors == ["no field would change"] and not os.path.exists(lw.log)


def test_a_second_correction_and_an_unrelated_edit_keep_the_latest_quote(lw):
    seed(lw)
    assert edit(lw, "second try").ok and edit(lw, CLEAN).ok
    assert app().lifecycle.edit_fact("p1", "r", notes="n", **kw(lw)).ok
    assert quotes(lw.build()) == [GARBLED, "second try", CLEAN, CLEAN]


def test_a_retracted_fact_is_not_edited(lw):
    seed(lw)
    assert app().lifecycle.retract("p1", "wrong", **kw(lw)).ok
    assert not edit(lw, CLEAN).ok


def test_a_private_word_in_the_new_quote_makes_the_fact_private(lw):
    from knowledge.privacy import privacy
    from knowledge.review import lifecycle_rules
    current = {"statement": "Plain.", "visibility": "normal", "source_quote": "x"}
    changes, note = lifecycle_rules.privacy_floor_note(current, {"source_quote": "about Zebediah"}, "alpha",
                                                       privacy.Rules(keywords=("Zebediah",)))
    assert changes["visibility"] == "private" and note


# ---------------------------------------------------------------- logs written before the quote was carried

def test_an_old_line_keeps_the_entrys_quote(world):
    world.seed(general=[entry("k1", source_quote=GARBLED)])
    with open(world.log, "w") as f:
        f.write(old_line("k1", 2, T2))
    con = world.build()
    assert con.execute("SELECT source_quote FROM facts").fetchone()[0] == GARBLED and quotes(con) == [GARBLED, GARBLED]


def test_an_old_line_after_a_correction_keeps_the_corrected_quote(world):
    world.seed(general=[entry("k1", source_quote=GARBLED)])
    assert world.append("k1", {"source_quote": CLEAN}, at=T2).ok
    with open(world.log, "a") as f:
        f.write(old_line("k1", 3, T3))
    assert quotes(world.build()) == [GARBLED, CLEAN, CLEAN]


def test_a_fact_without_a_quote_stays_without_one(world):
    world.seed(general=[entry("k1")])
    with open(world.log, "w") as f:
        f.write(old_line("k1", 2, T2))
    assert world.append("k1", {"notes": "n"}, at=T3).ok
    assert quotes(world.build()) == [None, None, None]


def test_a_quote_that_is_not_text_is_refused(world):
    with pytest.raises(world.rv.RevisionError, match="source_quote"):
        world.rv.parse_log([old_line("k1", 2, T2, source_quote=5)], "log")


# ---------------------------------------------------------------- the citation's copy of the quote

def test_write_back_corrects_the_citations_copy_and_leaves_other_citations(world):
    from knowledge.facts import revisions_store
    world.seed(general=[entry("k1", source_quote=GARBLED)])
    con = world.build()
    con.execute("INSERT INTO sources (id, name, source_type) VALUES (901, 'A', 'primary'), (902, 'B', 'primary')")
    fid = con.execute("SELECT id FROM facts").fetchone()[0]
    con.executemany("INSERT INTO fact_sources (fact_id, source_id, locator, quote) VALUES (?, ?, 'p. 1', ?)",
                    [(fid, 901, GARBLED), (fid, 902, "another quote")])
    res = world.append("k1", {"source_quote": CLEAN}, at=T2)
    assert res.ok
    from knowledge.facts import revision_apply_rules
    revisions_store.SqliteRevisionRepository(con).write_back(revision_apply_rules.write_back(fid, res.revision, {"k1": fid}))
    assert [r[0] for r in con.execute("SELECT quote FROM fact_sources ORDER BY source_id")] == [CLEAN, "another quote"]


# ---------------------------------------------------------------- the two ways in

def test_the_review_page_shows_and_saves_the_quote(ib):
    seed(ib)
    make_repo(ib)
    srv = ib.start()
    assert 'name="source_quote"' in call(srv, "GET", "/", accept_json=False)[2]
    status, res = act(srv, action="edit_fact", ref="p1", reason="garbled", statement="Plain one.", source_quote="line one\r\nline two")
    assert status == 200 and res["ok"], res
    assert json.loads(ib.log_lines()[-1])["source_quote"] == "line one\nline two"


def test_the_review_page_can_edit_a_fact_that_has_no_quote(ib):
    ib.seed(general=[pend("p1", "Plain one.", date_added=T1)])
    make_repo(ib)
    status, res = act(ib.start(), action="edit_fact", ref="p1", reason="r", statement="Better.", source_quote="")
    assert status == 200 and res["ok"], res
    assert json.loads(ib.log_lines()[-1])["source_quote"] is None


def test_the_command_takes_a_quote():
    out = subprocess.run([sys.executable, KNOWLEDGE, "edit", "--help"], capture_output=True, text=True)
    assert "--source-quote" in out.stdout, out.stderr


# ---------------------------------------------------------------- a database that is the source of truth

def test_migrating_gives_every_old_revision_the_facts_quote():
    import sqlite3
    from knowledge.database import migration_rules
    con = sqlite3.connect(":memory:")
    con.executescript("""CREATE TABLE facts (id INTEGER PRIMARY KEY, source_quote TEXT);
                         CREATE TABLE fact_revisions (id INTEGER PRIMARY KEY, fact_id INTEGER, revision INTEGER);
                         INSERT INTO facts VALUES (1, 'q'), (2, NULL);
                         INSERT INTO fact_revisions (fact_id, revision) VALUES (1, 1), (1, 2), (2, 1);""")
    for statement in migration_rules.MIGRATIONS[7]:
        con.execute(statement)
    assert con.execute("SELECT fact_id, source_quote FROM fact_revisions ORDER BY id").fetchall() == [(1, "q"), (1, "q"), (2, None)]


def test_normal_mode_never_shows_a_quote_through_history(world):
    from knowledge.privacy import modes
    assert "source_quote" in modes.NORMAL_HIDDEN_FIELDS
    world.seed(general=[entry("k1", source_quote="QUOTEMARK", visibility="normal")])
    con = world.build()
    session = modes.Session()
    modes.set_mode(session, "normal")
    from knowledge.recall import modes_store
    for name in ("get_history", "get_fact_as_of", "get_fact"):
        fn = getattr(modes_store, name, None)
        if fn is not None:
            args = (T3,) if name == "get_fact_as_of" else ()
            assert "QUOTEMARK" not in repr(fn(session, con, 1, *args)), name
