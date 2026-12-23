"""Adapter for review (#6): the reads behind the review queue, from the built db: the pending rows and
the subject tree. The decisions are in `review_rules`; the use case is `review_service`.
"""

__arbor__ = {"ring": "infrastructure"}

import os

import revisions_store


def db_exists(db_path):
    """Whether the built db file is there."""
    return os.path.exists(db_path)


def list_pending(db):
    """Pending facts of a built db, oldest first (date_added, then id). `db` is a sqlite connection
    or a path (opened read-only). Each row: id, source_key, subject, statement, visibility,
    trust_level, captured_via, session_id, captured_at, source_quote, date_added."""
    with revisions_store.connection(db) as con:
        cur = con.execute(
            """SELECT f.id, f.source_key, s.name AS subject, f.statement, f.visibility, f.trust_level,
                      f.captured_via, f.session_id, f.captured_at, f.source_quote, f.date_added
               FROM facts f JOIN subjects s ON s.id = f.subject_id
               WHERE f.status = 'pending' ORDER BY f.date_added, f.id""")
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]


def subject_parents(db):
    """{subject name: parent name | None} from the db (read-only). Raises on an unreadable db."""
    with revisions_store.connection(db) as con:
        rows = con.execute("SELECT s.name, p.name FROM subjects s LEFT JOIN subjects p ON p.id = s.parent_id").fetchall()
    return {n: p for n, p in rows}
