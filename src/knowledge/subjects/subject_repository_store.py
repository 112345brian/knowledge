"""SQLite adapter for `subject_files_port.SubjectRepository` over the build database's subjects tables.

It stores what it is told and decides nothing: which subject a name means, which alias may be claimed and what a
hierarchy entry defaults to are `identity_service` and `subject_rules`. The one translation it owns is the
database's refusal of an alias (the table's uniqueness and the schema's triggers), which becomes `AliasRejected`.
Each `add` allocates its row when called, in call order (the golden dump compares the ids). It never commits; the
step that owns the connection does."""

__arbor__ = {"ring": "infrastructure"}

import sqlite3
from typing import Dict, List, Mapping, Optional, Sequence

from knowledge.base import build_records as r
from knowledge.subjects import subject_rules
from knowledge.subjects import subjects_store
from knowledge.subjects.subject_files_port import AliasRejected


_NAMED = """SELECT s.id, s.name, s.domain, p.name, s.parent_relation, s.description, s.deprecated, r.name
    FROM subjects s LEFT JOIN subjects p ON p.id = s.parent_id
    LEFT JOIN subjects r ON r.id = s.replaced_by_subject_id ORDER BY s.name"""


def read_entries(con):
    """Every stored subject as a subjects.json entry."""
    aliases: Dict[int, List[str]] = {}
    for subject_id, alias in con.execute("SELECT subject_id, alias FROM subject_aliases ORDER BY alias"):
        aliases.setdefault(subject_id, []).append(alias)
    return [subject_rules.Subject(name, domain, parent, relation if parent else None, description,
                                  tuple(aliases.get(row_id, ())), bool(deprecated), replaced_by).to_dict()
            for row_id, name, domain, parent, relation, description, deprecated, replaced_by
            in con.execute(_NAMED).fetchall()]


def read_parents(con):
    """{name: parent name or None} for every subject."""
    return {row[1]: row[3] for row in con.execute(_NAMED)}


def read_deprecated(con):
    return [r[0] for r in con.execute("SELECT name FROM subjects WHERE deprecated = 1")]


def subject_id(con, name):
    """The id of the subject named `name` (not an alias)."""
    return con.execute("SELECT id FROM subjects WHERE name = ?", (name,)).fetchone()[0]


def rename(con, old, new):
    """The same row under a new name, with the old name as its alias."""
    row_id = subject_id(con, old)
    con.execute("DELETE FROM subject_aliases WHERE alias = ? AND subject_id = ?", (new, row_id))
    con.execute("UPDATE subjects SET name = ? WHERE id = ?", (new, row_id))
    SqliteSubjects(con).add_alias(row_id, old)


def write_entry(con, entry):
    """Store the entry's parent, description, deprecation, replacement and aliases on the stored subject of that
    name. Its domain is not touched."""
    row_id = subject_id(con, entry["name"])
    replaced_by = None if entry["replaced_by"] is None else subject_id(con, entry["replaced_by"])
    parent_id = None if entry["parent"] is None else subject_id(con, entry["parent"])
    con.execute("UPDATE subjects SET parent_id = ?, parent_relation = ?, description = ?, deprecated = ?, "
                "replaced_by_subject_id = ? WHERE id = ?",
                (parent_id, entry["relation"] or subject_rules.DEFAULT_RELATION, entry["description"],
                 int(entry["deprecated"]), replaced_by, row_id))
    stored = {r[0] for r in con.execute("SELECT alias FROM subject_aliases WHERE subject_id = ?", (row_id,))}
    for alias in stored - set(entry["aliases"]):
        con.execute("DELETE FROM subject_aliases WHERE alias = ?", (alias,))
    for alias in entry["aliases"]:
        if alias not in stored:
            SqliteSubjects(con).add_alias(row_id, alias)


def merge_rows(con, old, into, into_parent):
    """In the subject tables, `old` becomes part of `into`: its children, replacement links and aliases move, its row
    goes and its name becomes an alias. The rows of other tables that point at it must have been moved first."""
    old_id, into_id = subject_id(con, old), subject_id(con, into)
    parent_id = None if into_parent is None else subject_id(con, into_parent)
    con.execute("UPDATE subjects SET parent_id = ? WHERE id = ?", (parent_id, into_id))
    con.execute("UPDATE subjects SET parent_id = ? WHERE parent_id = ? AND id != ?", (into_id, old_id, into_id))
    con.execute("UPDATE subjects SET replaced_by_subject_id = ? WHERE replaced_by_subject_id = ?", (into_id, old_id))
    con.execute("UPDATE subjects SET description = COALESCE(description, (SELECT description FROM subjects WHERE id = ?)), "
                "listed = MAX(listed, (SELECT listed FROM subjects WHERE id = ?)) WHERE id = ?", (old_id, old_id, into_id))
    con.execute("UPDATE subject_aliases SET subject_id = ? WHERE subject_id = ?", (into_id, old_id))
    con.execute("DELETE FROM subjects WHERE id = ?", (old_id,))
    SqliteSubjects(con).add_alias(into_id, old)


class SqliteSubjects:
    def __init__(self, con: sqlite3.Connection):
        self._con = con

    def find_by_name(self, name: str) -> Optional[r.SubjectId]:
        row = self._con.execute("SELECT id FROM subjects WHERE name = ?", (name,)).fetchone()
        return r.SubjectId(row[0]) if row else None

    def find_by_alias(self, alias: str) -> Optional[r.SubjectId]:
        row = self._con.execute("SELECT subject_id FROM subject_aliases WHERE alias = ?", (alias,)).fetchone()
        return r.SubjectId(row[0]) if row else None

    def ids_by_name(self) -> Mapping[str, r.SubjectId]:
        return {name: r.SubjectId(i) for i, name in self._con.execute("SELECT id, name FROM subjects")}

    def add(self, name: str, domain: Optional[str] = None) -> r.SubjectId:
        if domain is None:
            cur = self._con.execute("INSERT INTO subjects (name) VALUES (?)", (name,))
        else:
            cur = self._con.execute("INSERT INTO subjects (name, domain) VALUES (?, ?)", (name, domain))
        return r.SubjectId(cur.lastrowid)

    def ensure(self, name: str, domain: str) -> None:
        self._con.execute("INSERT OR IGNORE INTO subjects (name, domain) VALUES (?, ?)", (name, domain))

    def set_hierarchy(self, subject_id: r.SubjectId, parent_id: Optional[r.SubjectId], relation: str,
                      description: Optional[str], deprecated: bool) -> None:
        self._con.execute(
            "UPDATE subjects SET parent_id = ?, parent_relation = ?, description = ?, deprecated = ?, listed = 1 "
            "WHERE id = ?",
            (parent_id, relation, description, 1 if deprecated else 0, subject_id))

    def set_replacement(self, subject_id: r.SubjectId, replaced_by_id: r.SubjectId) -> None:
        self._con.execute("UPDATE subjects SET replaced_by_subject_id = ? WHERE id = ?", (replaced_by_id, subject_id))

    def add_alias(self, subject_id: r.SubjectId, alias: str) -> None:
        try:
            self._con.execute("INSERT INTO subject_aliases (subject_id, alias) VALUES (?, ?)", (subject_id, alias))
        except sqlite3.IntegrityError as err:
            raise AliasRejected(str(err)) from None

    def count_with_parent(self) -> int:
        return self._count("SELECT COUNT(*) FROM subjects WHERE parent_id IS NOT NULL")

    def count_aliases(self) -> int:
        return self._count("SELECT COUNT(*) FROM subject_aliases")

    def count_deprecated(self) -> int:
        return self._count("SELECT COUNT(*) FROM subjects WHERE deprecated = 1")

    def read_file(self, path: str) -> Optional[Sequence[subject_rules.Subject]]:
        return subjects_store.read_file(path)

    def _count(self, sql: str) -> int:
        return self._con.execute(sql).fetchone()[0]
