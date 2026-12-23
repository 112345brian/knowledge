"""`db refresh` end to end on the fixture world: the importers build a scratch database and only the imported tables of
the live one follow it."""
import csv
import os
import sqlite3
import subprocess
import sys

import pytest

from knowledge.database import migration_rules
from pipeline_world import build_world

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CURATED = ("facts", "fact_revisions", "fact_sources", "claims", "claim_facts", "entities", "fact_metric_links")


def cli(env, *args, ok=True):
    p = subprocess.run([sys.executable, "-m", "knowledge", *args], env=env, cwd=REPO,
                       capture_output=True, text=True)
    assert (p.returncode == 0) is ok, p.stdout + p.stderr
    return p.stdout + p.stderr


def rows(db, table):
    con = sqlite3.connect(db)
    try:
        return sorted(map(repr, con.execute(f"SELECT * FROM {table}")))
    finally:
        con.close()


def sql(db, *statements):
    con = sqlite3.connect(db)
    try:
        con.execute("PRAGMA foreign_keys = ON")
        for statement in statements:
            con.execute(statement)
        con.commit()
    finally:
        con.close()


@pytest.fixture
def world(tmp_path):
    env = build_world(tmp_path)
    cli(env, "build")
    db = next(os.path.join(d, "knowledge.db") for d, _, files in os.walk(tmp_path) if "knowledge.db" in files)
    return env, db, str(tmp_path)


def test_a_database_built_from_files_is_refused(world):
    env, db, _ = world
    assert "built from files" in cli(env, "db", "refresh", ok=False)


def test_unchanged_inputs_change_nothing_and_curated_edits_survive(world):
    env, db, _ = world
    sql(db, f"PRAGMA application_id = {migration_rules.LIVE_APPLICATION_ID}",
        "UPDATE facts SET statement = 'edited in the database' WHERE id = 1")
    before = {t: rows(db, t) for t in CURATED + ("sources", "measurements", "scrobbles", "subjects", "artists")}
    out = cli(env, "db", "refresh")
    assert "already up to date" in out, out
    assert {t: rows(db, t) for t in before} == before


def test_a_changed_input_is_merged_and_lost_links_are_derived_again(world):
    env, db, root = world
    sql(db, f"PRAGMA application_id = {migration_rules.LIVE_APPLICATION_ID}",
        "UPDATE sources SET status = 'retracted', status_date = '2026-01-01' WHERE citekey = (SELECT MIN(citekey) FROM sources)",
        "DELETE FROM fact_measurements")
    concerts = next(os.path.join(d, f) for d, _, files in os.walk(root) for f in files
                    if f.endswith(".csv") and "Concert" in open(os.path.join(d, f), encoding="utf-8").readline())
    with open(concerts, "a", encoding="utf-8", newline="") as f:
        csv.writer(f).writerow(["Act New", "2025-01-01", "", "The Venue, Town, ST", ""])
    facts = rows(db, "facts")
    out = cli(env, "db", "refresh")
    assert "concert_attendances: +1 ~0 -0" in out and "artists: +1" in out, out
    assert "sources: +0 ~1" in out, out                       # the files are the truth for what is imported
    assert rows(db, "facts") == facts and rows(db, "fact_measurements")
    assert os.path.exists(os.path.join(os.path.dirname(db), "knowledge-normal.db"))
    assert "already up to date" in cli(env, "db", "refresh")


def test_a_refused_merge_leaves_the_database_as_it_was(world):
    env, db, root = world
    sql(db, f"PRAGMA application_id = {migration_rules.LIVE_APPLICATION_ID}",
        "INSERT INTO measurements (subject_id, metric_id, value, measured_at, source_id, trust_level)"
        " SELECT subject_id, metric_id, n.value, measured_at, source_id, trust_level FROM measurements,"
        " (WITH RECURSIVE c(value) AS (SELECT 1000 UNION ALL SELECT value + 1 FROM c WHERE value < 1200) SELECT value FROM c) n"
        " WHERE measurements.id = 1")
    before = {t: rows(db, t) for t in ("measurements", "sources", "fact_measurements")}
    out = cli(env, "db", "refresh", ok=False)
    assert "--allow-large-delete" in out, out
    assert {t: rows(db, t) for t in before} == before
    assert "measurements: +0 ~0 -201" in cli(env, "db", "refresh", "--allow-large-delete")
