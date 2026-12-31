"""Every MCP read asks whether the storage is still the right one, and search picks its statuses in SQL."""
import io
import json
import os
import sqlite3

import pytest

import appctx
from knowledge.app import mcp
from knowledge.app import mcp_server
from knowledge.base.locations import Locations
from knowledge.database import migration_rules
from knowledge.privacy import modes
from knowledge.recall import modes_store

SCHEMA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "knowledge", "schema.sql")
READS = [("search_facts", {"terms": "creatine"}), ("list_subjects", {})]


def make_db(path, live=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    with open(SCHEMA, encoding="utf-8") as f:
        con.executescript(f.read())
    con.execute("INSERT INTO subjects (id, name, domain, private) VALUES (1, 'open', 'g', 0)")
    add(con, 1, "Creatine open fact.")
    if live:
        con.execute(f"PRAGMA application_id = {migration_rules.LIVE_APPLICATION_ID}")
    con.commit()
    con.close()


def add(con, fid, text, status="active", visibility="normal"):
    con.execute("INSERT INTO facts (id, subject_id, statement, trust_level, freshness, visibility, source_key, status) "
                "VALUES (?, 1, ?, 'low', 'unreviewed', ?, ?, ?)", (fid, text, visibility, f"k{fid}", status))


def locations(tmp_path, mode="normal"):
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    return Locations(knowledge_db_dir=str(tmp_path / "db"), private_data_dir=str(data), mcp_mode=mode)


def mark(locs):
    with open(locs.live_markers[0], "w", encoding="utf-8") as f:
        f.write("{}")


def message(name, arguments):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})


def call(app, name, arguments):
    """One tool call through the handler every transport builds from the container."""
    handler = mcp.compose(app.mcp_capture, app.mcp_lookup, "t", app.mcp_source_pages).handle_line
    result = json.loads(handler(message(name, arguments)))["result"]
    return result["isError"], result["content"][0]["text"]


def assert_stale(reply):
    is_error, text = reply
    assert is_error and "source of truth" in text and "know build" not in text, text


@pytest.mark.parametrize("name,arguments", READS)
@pytest.mark.parametrize("present", [False, True], ids=["missing", "stale"])
def test_a_marked_install_refuses_reads_without_its_live_database(tmp_path, name, arguments, present):
    locs = locations(tmp_path)
    if present:
        make_db(locs.db_path)
    mark(locs)
    assert_stale(call(appctx.app(locs), name, arguments))


def test_a_long_running_server_checks_on_each_call(tmp_path):
    locs = locations(tmp_path)
    make_db(locs.db_path, live=True)
    mark(locs)
    app = appctx.app(locs)
    out = io.StringIO()
    handler = mcp.compose(app.mcp_capture, app.mcp_lookup, "t", app.mcp_source_pages).handle_line
    assert call(app, "search_facts", {"terms": "creatine"})[0] is False
    os.remove(locs.db_path)
    make_db(locs.db_path)                       # an old build put back where the live database was
    assert json.loads(handler(message("search_facts", {"terms": "creatine"})))["result"]["isError"] is True
    for name, arguments in READS:               # stdio
        out = io.StringIO()
        mcp_server.serve(app, io.StringIO(message(name, arguments) + "\n"), out, "s", io.StringIO())
        result = json.loads(out.getvalue())["result"]
        assert_stale((result["isError"], result["content"][0]["text"]))


@pytest.mark.parametrize("name,arguments", READS)
def test_an_unmarked_install_without_a_database_is_still_told_to_build(tmp_path, name, arguments):
    is_error, text = call(appctx.app(locations(tmp_path)), name, arguments)
    assert is_error and "know build" in text


@pytest.mark.parametrize("name,arguments", READS)
def test_off_is_reported_before_the_storage_is_looked_at(tmp_path, name, arguments):
    locs = locations(tmp_path, "off")
    mark(locs)
    is_error, text = call(appctx.app(locs), name, arguments)
    assert is_error and "ModeOff" in text


def test_add_fact_on_a_marked_install_without_its_database_writes_nothing(tmp_path):
    locs = locations(tmp_path)
    mark(locs)
    assert_stale(call(appctx.app(locs), "add_fact", {
        "subject": "supplements", "statement": "Creatine is dosed daily.", "trust_level": "medium",
        "source_quote": "dosed daily", "recheck_by": "2031-01-01"}))
    assert not os.path.exists(locs.data_path) and not os.path.exists(locs.db_path)


# ------------------------------------------------------------------ which statuses search returns


def test_the_search_statuses_are_a_mode_rule():
    assert modes.search_statuses(False) == ["active"]
    assert modes.search_statuses(True) == ["active", "pending"]


@pytest.fixture
def con(tmp_path):
    path = str(tmp_path / "db" / "knowledge.db")
    make_db(path)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    add(con, 2, "Creatine pending fact.", status="pending")
    add(con, 3, "Creatine private fact.", visibility="private")
    con.execute("INSERT INTO sources (id, name, source_type) VALUES (1, 'A paper', 'primary')")
    con.execute("INSERT INTO fact_sources (fact_id, source_id, locator) VALUES (1, 1, 'p. 2')")
    yield con
    con.close()


def hits(con, mode, **filters):
    return modes_store.search_hits(modes.Session(mode=mode), con, "creatine", **filters)


@pytest.mark.parametrize("mode,plain,pending", [("normal", [1], [1, 2]), ("private", [1, 3], [1, 2, 3])])
def test_hits_are_the_current_statuses_the_mode_may_see(con, mode, plain, pending):
    assert sorted(r["id"] for r in hits(con, mode)) == plain
    assert sorted(r["id"] for r in hits(con, mode, include_pending=True)) == pending


def test_hits_carry_their_source_key_and_sources(con):
    by_id = {r["id"]: r for r in hits(con, "private")}
    assert by_id[1]["source_key"] == "k1" and by_id[1]["sources"] == [{"name": "A paper", "locator": "p. 2"}]
    assert by_id[3]["source_key"] == "k3" and by_id[3]["sources"] == []


def test_no_match_is_empty_and_the_filters_still_apply(con):
    assert modes_store.search_hits(modes.Session(mode="private"), con, "zebra") == []
    assert hits(con, "private", subject="nothing") == []
    assert len(hits(con, "private", limit=1)) == 1
    with pytest.raises(modes.ModeOff):
        hits(con, "off")


def test_more_than_the_maximum_of_retired_matches_does_not_hide_the_active_ones(con):
    for fid in range(10, 10 + modes.MAX_LIMIT + 5):
        add(con, fid, "Creatine creatine creatine.", status="superseded")     # ranks above the active ones
    assert sorted(r["id"] for r in hits(con, "private", limit=10)) == [1, 3]


def test_plain_search_in_private_mode_is_still_unrestricted(con):
    add(con, 4, "Creatine retired fact.", status="retracted")
    rows = modes_store.search_facts(modes.Session(mode="private"), con, "creatine")
    assert sorted(r["id"] for r in rows) == [1, 2, 3, 4] and "source_key" not in rows[0]
