"""The measurements import files a reading under the subject a name MEANS: an alias resolves to its subject rather
than creating a second one, which the database refuses (`subjects_not_an_alias`)."""
import os
import sqlite3
from types import SimpleNamespace

from knowledge.subjects import subject_repository_store
from knowledge.client import measurements_service

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE = os.path.join(REPO, "src", "knowledge")


def test_an_alias_name_uses_the_subject_it_stands_for():
    con = sqlite3.connect(":memory:")
    con.executescript(open(os.path.join(CODE, "schema.sql")).read())
    subjects = subject_repository_store.SqliteSubjects(con)
    canonical = subjects.add("body-composition")
    con.execute("INSERT INTO subject_aliases (alias, subject_id) VALUES ('body-comp', ?)", (canonical,))
    deps = SimpleNamespace(measurements=None, sources=None, subjects=subjects)
    run = measurements_service._Run(deps, "2026-01-01")
    assert run.subject_id("body-comp") == canonical == run.subject_id("body-composition")
    assert run.subject_id("new-one") != canonical
    assert con.execute("SELECT count(*) FROM subjects").fetchone()[0] == 2
