"""Read-only entity and subject queries for the CLI."""

__arbor__ = {"ring": "infrastructure"}

from knowledge.recall import fact_queries


def entity_link_counts(db_path):
    try:
        con = fact_queries.connect(db_path)
    except fact_queries.DatabaseNotFound:
        return {}
    try:
        return {key: count for key, count in con.execute(
            "SELECT e.entity_key, COUNT(fe.fact_id) FROM entities e "
            "LEFT JOIN fact_entities fe ON fe.entity_id = e.id GROUP BY e.id")}
    except Exception:
        return {}
    finally:
        con.close()


def known_subjects(db_path):
    try:
        con = fact_queries.connect(db_path)
    except fact_queries.DatabaseNotFound:
        return {}
    try:
        return {name: domain for name, domain in con.execute("SELECT name, domain FROM subjects")}
    except Exception:
        return {}
    finally:
        con.close()


def has_imported_rows(db_path, name):
    """Whether a table other than the facts and the subjects' own holds rows under the subject `name`."""
    try:
        con = fact_queries.connect(db_path)
    except fact_queries.DatabaseNotFound:
        return False
    try:
        tables = [r[0] for r in con.execute(
            "SELECT m.name FROM sqlite_master m JOIN pragma_table_info(m.name) c ON c.name = 'subject_id' "
            "WHERE m.type = 'table' AND m.name NOT IN ('facts', 'subject_aliases')")]
        return any(con.execute(f'SELECT 1 FROM "{table}" t JOIN subjects s ON s.id = t.subject_id WHERE s.name = ? '
                               "LIMIT 1", (name,)).fetchone() for table in tables)
    finally:
        con.close()


def subject_parents(db_path):
    """{subject: parent name or None} in the built database; empty when there is none."""
    return {row["name"]: row["parent"] for row in subject_rows(db_path)} if known_subjects(db_path) else {}


def subject_rows(db):
    """`db` is a read-only connection (left open) or the path of the built db (opened and closed here)."""
    owns_connection = isinstance(db, str)
    con = fact_queries.connect(db) if owns_connection else db
    try:
        rows = [dict(row) for row in con.execute(
            """SELECT s.id, s.name, s.domain, p.name AS parent, s.parent_relation AS relation, s.description,
                      s.deprecated, r.name AS replaced_by,
                      (SELECT COUNT(*) FROM facts f WHERE f.subject_id = s.id) AS n_facts
               FROM subjects s LEFT JOIN subjects p ON p.id = s.parent_id
               LEFT JOIN subjects r ON r.id = s.replaced_by_subject_id ORDER BY s.name""")]
        aliases = {}
        for subject_id, alias in con.execute("SELECT subject_id, alias FROM subject_aliases ORDER BY alias"):
            aliases.setdefault(subject_id, []).append(alias)
        for row in rows:
            row["aliases"] = aliases.get(row["id"], [])
            row["deprecated"] = bool(row["deprecated"])
            if not row["parent"]:
                row["relation"] = None
        return rows
    finally:
        if owns_connection:
            con.close()
