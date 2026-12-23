"""What two databases hold that should be the same: the curated data, by natural key, ids and build times aside.
Infrastructure ring (tach layer `infrastructure`). Imported tables are not compared: they come from the input files,
which `db refresh` merges and never removes from."""

__arbor__ = {"ring": "infrastructure"}

import sqlite3
from collections import Counter
from contextlib import closing

_FACT = "f.source_key"
_SUBJECT = "(SELECT name FROM subjects WHERE id = {})"
# name -> query; the first column names the row in a report, `visibility` marks the column privacy is judged by
PROJECTIONS = {
    "facts": f"SELECT {_FACT}, f.visibility, {_SUBJECT.format('f.subject_id')}, f.statement, f.trust_level, "
             "f.trust_rationale, f.status, f.is_original_claim, f.is_personal, f.date_added, f.recheck_by, "
             "f.recheck_rationale, f.notes, f.freshness, f.kind, f.valid_from, f.valid_to, f.applies_to, f.source_quote, "
             "(SELECT source_key FROM facts WHERE id = f.superseded_by_fact_id) FROM facts f",
    "revisions": "SELECT source_key || ' #' || revision, visibility, statement, trust_level, trust_rationale, status, "
                 "superseded_by, recheck_by, recheck_rationale, freshness, kind, valid_from, valid_to, applies_to, "
                 "notes, changed_via, change_reason FROM fact_revisions",
    "citations": f"SELECT {_FACT}, s.citekey, s.name, fs.locator, fs.quote FROM fact_sources fs "
                 "JOIN facts f ON f.id = fs.fact_id JOIN sources s ON s.id = fs.source_id",
    "subjects": f"SELECT s.name, s.domain, {_SUBJECT.format('s.parent_id')}, CASE WHEN s.parent_id IS NULL THEN NULL "
                f"ELSE s.parent_relation END, s.description, s.deprecated, {_SUBJECT.format('s.replaced_by_subject_id')}, "
                "s.private FROM subjects s",
    "subject aliases": f"SELECT a.alias, {_SUBJECT.format('a.subject_id')} FROM subject_aliases a",
    "entities": "SELECT entity_key, canonical_name, type, private, external_id, notes FROM entities",
    "entity aliases": "SELECT e.entity_key, a.alias FROM entity_aliases a JOIN entities e ON e.id = a.entity_id",
    "entity links": f"SELECT {_FACT}, e.entity_key FROM fact_entities l JOIN facts f ON f.id = l.fact_id "
                    "JOIN entities e ON e.id = l.entity_id",
}


def _rows(path, sql):
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as con:
        return Counter(con.execute(sql).fetchall())


def differences(first, second):
    """[(what, keys only in `first`, keys only in `second`)] for every projection that differs."""
    out = []
    for name, sql in PROJECTIONS.items():
        a, b = _rows(first, sql), _rows(second, sql)
        if a != b:
            out.append((name, sorted({str(r[0]) for r in a - b}), sorted({str(r[0]) for r in b - a})))
    return out


def exposed(live, built):
    """Source keys of facts that are private in `live` and that `built` does not hold as private under the same key:
    visible there, gone, or re-keyed (and then perhaps visible under the new one)."""
    sql = "SELECT source_key, visibility FROM facts"
    with closing(sqlite3.connect(f"file:{live}?mode=ro", uri=True)) as con:
        private = {key for key, visibility in con.execute(sql) if visibility == "private"}
    with closing(sqlite3.connect(f"file:{built}?mode=ro", uri=True)) as con:
        kept = {key for key, visibility in con.execute(sql) if visibility == "private"}
    return sorted(str(key) for key in private - kept)
