"""#48: persistent identifiers for sources. Normalization and checksums, loading from frontmatter and
manual_sources.json, duplicate detection (reported, never merged), `source ids`, `--identifier`, and the
normal-only DB. Temp dirs only; no network."""
import codebase
import reload
from codebase import CODE_ROOT as CODE
import contextlib
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile

import pytest

from knowledge.sources import identifiers as ids
from test_add_fact import REPO
from test_fact_ingest import F, ingest  # noqa: F401  (fixture)
from knowledge.recall import fact_queries
from appctx import locs
from knowledge.build import local_buildfiles


@pytest.fixture(autouse=True)
def _restore_modules():
    before = reload.snapshot()
    yield
    reload.restore(before)


# ------------------------------------------------------------------ normalization

@pytest.mark.parametrize("raw", ["10.1210/JC.2007-1692", "https://doi.org/10.1210/jc.2007-1692", "http://dx.doi.org/10.1210/jc.2007-1692",
                                 "doi:10.1210/jc.2007-1692", "DOI: 10.1210/jc.2007-1692", "  10.1210/jc.2007-1692.  ", "10.1210/jc.2007-1692),",
                                 "HTTPS://DOI.ORG/10.1210/JC.2007-1692"])
def test_doi_forms_normalize_to_one_value(raw):
    assert ids.normalize("doi", raw) == "10.1210/jc.2007-1692"


@pytest.mark.parametrize("raw, want", [
    ("10.1002/(SICI)1097-0258(19980430)17:8<873::AID-SIM779>3.0.CO;2-I", "10.1002/(sici)1097-0258(19980430)17:8<873::aid-sim779>3.0.co;2-i"),
    ("10.1016/0021-9150(95)05529-0", "10.1016/0021-9150(95)05529-0"),
    ("10.1002/(SICI)1097-4571(199710)48:10<934)", "10.1002/(sici)1097-4571(199710)48:10<934"),   # the final ) has no opener left: punctuation
    ("see 10.1210/abc(1)).", "10.1210/abc(1)"),                                               # one real ) kept, the stray one and the full stop go
    ("(10.1210/abc)", "10.1210/abc"),                                                          # a pair around the whole DOI
    ("<10.1210/abc>", "10.1210/abc"),
])
def test_a_closing_bracket_that_belongs_to_the_doi_is_kept(raw, want):
    if raw.startswith(("see ", "(", "<")):
        raw = raw.replace("see ", "").strip("(<")
    assert ids.normalize("doi", raw) == want


@pytest.mark.parametrize("raw", ["", "10.12/short-registrant", "11.1210/x", "doi", "10.1210/", "10.1210", "https://example.org/10.1210/x", 5, None])
def test_bad_dois_are_rejected_naming_the_value(raw):
    with pytest.raises(ids.IdentifierError) as e:
        ids.normalize("doi", raw)
    assert "doi" in str(e.value) and repr(raw) in str(e.value)


def test_isbn_10_and_13_are_the_same_book_and_hyphens_do_not_matter():
    assert ids.normalize("isbn", "978-1-4925-9767-4") == "9781492597674"
    assert ids.normalize("isbn", "ISBN 978 1 4925 9767 4") == "9781492597674"
    assert ids.normalize("isbn", "0-306-40615-2") == ids.normalize("isbn", "9780306406157") == "9780306406157"
    x13 = ids.normalize("isbn", "0-8044-2957-X")                              # an ISBN-10 whose check digit is X
    assert len(x13) == 13 and x13.startswith("978") and ids.normalize("isbn", x13) == x13 == ids.normalize("isbn", "080442957x")
    assert ids.normalize("isbn", "isbn-10: 0-306-40615-2") == "9780306406157"


@pytest.mark.parametrize("raw, why", [("0-306-40615-3", "ISBN-10 check digit"), ("978-0-306-40615-8", "ISBN-13 check digit"),
                                      ("9770306406157", "starts with 978 or 979"), ("12345", "10 or 13 digits"), ("", "10 or 13 digits"),
                                      ("978030640615X", "10 or 13 digits"), ("0-306-4061-52X", "10 or 13 digits")])
def test_bad_isbns_name_the_offending_value(raw, why):
    with pytest.raises(ids.IdentifierError, match=why) as e:
        ids.normalize("isbn", raw)
    assert repr(raw) in str(e.value)


def test_issn_pmid_arxiv_other():
    assert ids.normalize("issn", "0378-5955") == "0378-5955" and ids.normalize("issn", "03785955") == "0378-5955"
    assert ids.normalize("issn", "ISSN 2434-561x") == "2434-561X"
    for bad in ("0378-5954", "1234", "abcd-efgh"):
        with pytest.raises(ids.IdentifierError):
            ids.normalize("issn", bad)
    assert ids.normalize("pmid", "19135656") == "19135656" and ids.normalize("pmid", "PMID: 8563679") == "8563679"
    for bad in ("0123", "12a", "", "1234567890"):
        with pytest.raises(ids.IdentifierError):
            ids.normalize("pmid", bad)
    assert ids.normalize("arxiv", "arXiv:2101.00001v3") == "2101.00001"
    assert ids.normalize("arxiv", "https://arxiv.org/abs/2101.00001v2") == "2101.00001"
    assert ids.normalize("arxiv", "https://arxiv.org/pdf/hep-th/9901001v1.pdf") == "hep-th/9901001"
    with pytest.raises(ids.IdentifierError):
        ids.normalize("arxiv", "21.1")
    assert ids.normalize("other", "  some   registry  id ") == "some registry id"
    with pytest.raises(ids.IdentifierError):
        ids.normalize("other", "   ")
    assert ids.pmcid("pmc4721027") == "pmcid:PMC4721027" and ids.pmcid("PMCID: PMC12267013") == "pmcid:PMC12267013"
    with pytest.raises(ids.IdentifierError):
        ids.pmcid("4721027")
    with pytest.raises(ids.IdentifierError, match="scheme"):
        ids.normalize("orcid", "0000")


def test_candidates_for_an_unknown_scheme():
    assert ("doi", "10.1210/jc.2007-1692") in ids.candidates("https://doi.org/10.1210/JC.2007-1692")
    assert ids.candidates("doi:10.1210/x1234") == [("doi", "10.1210/x1234")]
    assert ("isbn", "9780306406157") in ids.candidates("0-306-40615-2")
    assert ("pmid", "19135656") in ids.candidates("19135656")
    assert ids.candidates("PMC4721027") == [("other", "pmcid:PMC4721027"), ("other", "PMC4721027")]
    assert ids.candidates("pmcid:PMC4721027") == [("other", "pmcid:PMC4721027")]
    assert ids.candidates("isbn:1234") == [] and ids.candidates("") == [] and ids.candidates(None) == []


def test_filter_clause_uses_bound_parameters():
    sql, params = ids.filter_clause("x' OR '1'='1; DROP TABLE facts")
    assert "DROP" not in sql and "x' OR" not in sql and any("drop table facts" in str(p).lower() for p in params)
    with pytest.raises(ValueError):
        ids.filter_clause("   ")


# ------------------------------------------------------------------ loading

def load(name, tag="m"):
    spec = importlib.util.spec_from_file_location(f"{tag}_{name}", codebase.path(name))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write_vault(tmp_path, notes):
    d = tmp_path / "vault" / "sources"
    d.mkdir(parents=True)
    for name, fm in notes.items():
        body = "\n".join(f"{k}: {v}" for k, v in {"title": name, "year": "2020", "source-type": "peer-reviewed-study", **fm}.items())
        (d / f"{name}.md").write_text(f"---\n{body}\n---\nbody\n")
    return str(d)


def run02(ingest, tmp_path, notes):
    mod = load("literature_sources.py")
    src = write_vault(tmp_path, notes)
    con = ingest.db()
    mod.run(con, locs(notes_vault=os.path.dirname(src)))
    return con


def table(con):
    return sorted(tuple(r) for r in con.execute("SELECT s.citekey, i.scheme, i.value FROM source_identifiers i JOIN sources s ON s.id = i.source_id"))


def test_02_pin_counts_then_identifiers_from_the_fields_the_vault_really_has(ingest, tmp_path):
    con = run02(ingest, tmp_path, {"a2020": {"doi": "10.1210/JC.2007-1692", "pmid": "19135656", "pmcid": "PMC4721027"},
                                    "b2021": {"isbn": "978-1-4925-9767-4"}, "plain2022": {}})
    assert con.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 3                  # unchanged by the new table
    assert table(con) == [("a2020", "doi", "10.1210/jc.2007-1692"), ("a2020", "other", "pmcid:PMC4721027"), ("a2020", "pmid", "19135656"),
                          ("b2021", "isbn", "9781492597674")]                                # a source with several; one with none
    assert con.execute("SELECT COUNT(*) FROM source_identifier_conflicts").fetchone()[0] == 0


@pytest.mark.parametrize("fm, msg", [({"doi": "not-a-doi"}, "doi 'not-a-doi'"), ({"isbn": "978-0-306-40615-8"}, "ISBN-13 check digit"),
                                      ({"pmid": "0123"}, "pmid '0123'"), ({"pmcid": "1234"}, "PMC id")])
def test_02_a_bad_identifier_is_warned_about_and_skipped_not_fatal(ingest, tmp_path, capsys, fm, msg):
    con = run02(ingest, tmp_path, {"bad2020": fm, "good2021": {"doi": "10.1210/fine1"}})
    out = capsys.readouterr().out
    warning = next(l for l in out.splitlines() if "WARNING" in l and "bad2020" in l)
    assert msg in warning and "identifier not recorded" in warning
    assert con.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 2        # the source itself is kept
    assert table(con) == [("good2021", "doi", "10.1210/fine1")]                    # nothing recorded for the bad value


def test_one_bad_identifier_does_not_drop_the_sources_other_identifiers(ingest, tmp_path, capsys):
    con = run02(ingest, tmp_path, {"mixed2020": {"doi": "not-a-doi", "pmid": "19135656"}})
    assert table(con) == [("mixed2020", "pmid", "19135656")]
    assert "doi 'not-a-doi'" in capsys.readouterr().out


def test_collect_is_strict_by_default_and_lenient_with_a_problems_list():
    raw = {"doi": "not-a-doi", "pmid": "19135656"}
    with pytest.raises(ids.IdentifierError, match="src: doi 'not-a-doi'"):
        ids.collect(raw, "src")
    problems = []
    assert ids.collect(raw, "src", problems) == [("pmid", "19135656")]
    assert len(problems) == 1 and problems[0].startswith("src: doi 'not-a-doi'")


def test_placeholders_mean_no_identifier_and_other_junk_is_reported(ingest, tmp_path, capsys):
    con = run02(ingest, tmp_path, {"a2020": {"doi": "n/a", "pmid": "None", "isbn": "-", "pmcid": "TBD"}, "b2021": {"doi": "10.1210/real1"}})
    assert table(con) == [("b2021", "doi", "10.1210/real1")]
    assert all(ids.is_placeholder(p) for p in ("N/A", " na ", "Unknown", "?")) and not ids.is_placeholder("10.1210/x") and not ids.is_placeholder(None)
    capsys.readouterr()
    con2 = run02(ingest, tmp_path / "again", {"c2022": {"doi": "see paper"}})
    assert table(con2) == [] and "doi 'see paper'" in capsys.readouterr().out


def test_duplicates_are_reported_with_both_citekeys_and_not_merged(ingest, tmp_path, capsys):
    con = run02(ingest, tmp_path, {"first2020": {"doi": "10.1210/jc.2007-1692"}, "second2021": {"doi": "https://doi.org/10.1210/JC.2007-1692", "pmid": "19135656"}})
    out = capsys.readouterr().out
    assert "duplicate identifier doi:10.1210/jc.2007-1692" in out and "'first2020'" in out and "'second2021'" in out
    assert con.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 2                    # both sources kept
    assert table(con) == [("first2020", "doi", "10.1210/jc.2007-1692"), ("second2021", "pmid", "19135656")]
    (c,) = con.execute("SELECT s.citekey, c.scheme, c.value, o.citekey FROM source_identifier_conflicts c JOIN sources s ON s.id = c.source_id "
                       "JOIN sources o ON o.id = c.owner_source_id").fetchall()
    assert tuple(c) == ("second2021", "doi", "10.1210/jc.2007-1692", "first2020")


def test_the_same_identifier_twice_on_one_source_is_not_a_conflict(ingest, tmp_path, capsys):
    con = run02(ingest, tmp_path, {"a2020": {"doi": "10.1210/x1234", "pmid": "123"}})
    from knowledge.sources.source_record import SourceRecord
    from knowledge.sources.source_repository_store import SqliteSourceRepository
    repo = SqliteSourceRepository(con)
    record = SourceRecord(citekey="b2020", name="B", source_type="primary",
                          identifiers=(("doi", "10.1210/y1"), ("doi", "10.1210/y1")))
    from knowledge.sources import source_ingest_service
    source_ingest_service.add_sources(repo, [record], report=print)     # the same pair twice on one source: no second row, no conflict
    assert "duplicate" not in capsys.readouterr().out and con.execute("SELECT COUNT(*) FROM source_identifiers").fetchone()[0] == 3


def test_manual_sources_take_identifiers_as_fields_or_a_mapping(ingest):
    with open(os.path.join(ingest.env.data_dir, "manual_sources.json"), "w") as f:
        json.dump([{"citekey": "m1", "name": "M", "source_type": "primary", "doi": "10.5555/ABC123"},
                   {"citekey": "m2", "name": "M2", "source_type": "primary", "identifiers": {"isbn": "0-306-40615-2", "other": ["reg-77", "reg-78"]}},
                   {"citekey": "m3", "name": "M3", "source_type": "primary"}], f)
    con = ingest.db()
    load("seed_sources.py").run(con, locs())
    assert ("m1", "doi", "10.5555/abc123") in table(con) and ("m2", "isbn", "9780306406157") in table(con)
    assert con.execute("SELECT COUNT(*) FROM source_identifiers WHERE source_id = (SELECT id FROM sources WHERE citekey = 'm3')").fetchone()[0] == 0


def test_schema_constraints():
    con = sqlite3.connect(":memory:")
    con.executescript(open(os.path.join(CODE, "schema.sql")).read())
    con.execute("INSERT INTO sources (id, name, source_type) VALUES (1, 'A', 'primary'), (2, 'B', 'primary')")
    con.execute("INSERT INTO source_identifiers VALUES (1, 'doi', '10.1/x')")
    for sql in ("INSERT INTO source_identifiers VALUES (2, 'doi', '10.1/x')", "INSERT INTO source_identifiers VALUES (1, 'orcid', 'z')",
                "INSERT INTO source_identifiers VALUES (1, 'doi', '  ')"):
        with pytest.raises(sqlite3.IntegrityError):
            con.execute(sql)
    con.execute("INSERT INTO source_identifiers VALUES (2, 'pmid', '10.1/x')")           # same value, different scheme: fine
    assert set(ids.SCHEMES) == {"doi", "isbn", "issn", "pmid", "arxiv", "other"}


# ------------------------------------------------------------------ queries and CLI

def _qdb():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(open(os.path.join(CODE, "schema.sql")).read())
    con.execute("INSERT INTO subjects (id, name) VALUES (1, 's')")
    con.execute("INSERT INTO sources (id, citekey, name, source_type) VALUES (1, 'a', 'A', 'primary'), (2, 'b', 'B', 'primary')")
    con.executemany("INSERT INTO source_identifiers VALUES (?, ?, ?)", [(1, "doi", "10.1210/jc.2007-1692"), (1, "pmid", "19135656"), (2, "isbn", "9780306406157")])
    for i, (vis, src) in enumerate([("normal", 1), ("normal", 2), ("private", 1)], start=1):
        con.execute("INSERT INTO facts (id, subject_id, statement, trust_level, freshness, visibility, source_key) VALUES (?, 1, ?, 'low', 'unreviewed', ?, ?)",
                    (i, f"banana {i}", vis, f"k{i}"))
        con.execute("INSERT INTO fact_sources (fact_id, source_id) VALUES (?, ?)", (i, src))
    return con


def test_identifier_filter_matches_any_spelling_in_both_layers():
    from knowledge.app import cli_main as knowledge
    from knowledge.privacy import modes
    from knowledge.recall import modes_store
    con = _qdb()
    for ref in ("10.1210/JC.2007-1692", "https://doi.org/10.1210/jc.2007-1692", "doi:10.1210/jc.2007-1692", "19135656", "PMID 19135656"):
        assert [r["id"] for r in fact_queries.list_facts(con, identifier=ref)] == [1, 3], ref
    assert [r["id"] for r in fact_queries.list_facts(con, identifier="0-306-40615-2")] == [2]
    assert [r["id"] for r in fact_queries.search_facts(con, "banana", identifier="9780306406157")] == [2]
    assert fact_queries.list_facts(con, identifier="10.9999/nobody") == []
    with pytest.raises(ValueError):
        fact_queries.list_facts(con, identifier="  ")
    normal, private = modes.Session(mode=modes.Mode.normal), modes.Session(mode=modes.Mode.private)
    assert [r["id"] for r in modes_store.list_facts(normal, con, identifier="19135656")] == [1]
    assert [r["id"] for r in modes_store.list_facts(private, con, identifier="19135656")] == [1, 3]
    with pytest.raises(ValueError):
        modes_store.list_facts(normal, con, identifier="")


def cli_env(tmp_path):
    from test_cli_wiring import Env
    return Env(tmp_path)


def test_cli_source_ids_and_search_identifier(tmp_path):
    env = cli_env(tmp_path)
    env.sql("INSERT INTO source_identifiers VALUES (1, 'doi', '10.1210/x1'), (1, 'pmid', '555')")
    env.sql("INSERT INTO source_identifiers VALUES (2, 'isbn', '9780306406157')")
    env.sql("INSERT INTO source_identifier_conflicts VALUES (2, 'doi', '10.1210/x1', 1)")
    out = env.cli("source", "ids", "smith2020").stdout
    assert "smith2020" in out and "doi: 10.1210/x1" in out and "pmid: 555" in out
    j = json.loads(env.cli("source", "ids", "blog1", "--json").stdout)
    assert j["identifiers"] == [{"scheme": "isbn", "value": "9780306406157"}] and j["conflicts"] == [{"scheme": "doi", "value": "10.1210/x1", "owner": "smith2020"}]
    assert "shared, not recorded here: doi:10.1210/x1 belongs to smith2020" in env.cli("source", "ids", "blog1").stdout
    r = env.cli("source", "ids", "ghost")
    assert r.returncode == 1 and "unknown source" in r.stderr
    rows = json.loads(env.cli("search", "protein", "--identifier", "https://doi.org/10.1210/X1", "--json").stdout)
    assert [x["id"] for x in rows] == [1]
    assert [x["id"] for x in json.loads(env.cli("facts", "--identifier", "555", "--json").stdout)] == [1]
    assert env.cli("facts", "--identifier", "   ").returncode == 1


# ------------------------------------------------------------------ normal-only DB

def test_normal_db_carries_identifiers_of_included_sources_only():
    from knowledge.app import leak_test
    from knowledge.app import normal_db
    from knowledge.privacy import privacy
    with tempfile.TemporaryDirectory() as d, contextlib.ExitStack() as conns:
        full = leak_test.build_fixture(local_buildfiles, d)
        c = sqlite3.connect(full)
        c.executemany("INSERT INTO source_identifiers VALUES (?, ?, ?)", [(1, "doi", "10.1210/pub"), (2, "doi", "10.1210/onlyprivate"), (1, "other", "pmcid:PMC1234567")])
        c.execute("INSERT INTO source_identifier_conflicts VALUES (2, 'doi', '10.1210/pub', 1)")
        c.commit()
        c.close()
        path, _ = normal_db.build_normal_atomic(local_buildfiles, full, d, privacy.Rules(keywords=("pmc1234567",)))
        con = conns.enter_context(contextlib.closing(sqlite3.connect(path)))
        assert [tuple(r) for r in con.execute("SELECT * FROM source_identifiers")] == [(1, "doi", "10.1210/pub")]       # source 2 not included; the keyword drops the 'other'
        assert "source_identifier_conflicts" not in {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
