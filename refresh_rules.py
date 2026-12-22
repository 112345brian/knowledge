"""Merging a freshly built database into the one that is the source of truth: the rules. Domain-services ring: pure.

A refresh builds a scratch database from the input files with the ordinary importers, then brings the IMPORTED tables
of the live database up to date with it. Curated tables (facts and their history, claims, entities, citations) have no
spec here, so nothing a refresh does can touch them.

Policies: `insert` adds what is missing and never changes or removes; `upsert` also updates a matched row; `mirror`
also removes a live row the scratch build no longer has, but only inside the scope that build speaks for (the values
of `scope` it holds, or the whole table when it has rows and no scope column). An input that yields nothing therefore
removes nothing.
"""

__arbor__ = {"ring": "domain_services"}

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

Row = Mapping[str, Any]

IGNORED = frozenset({"_rowid", "id", "date_added", "created_at"})   # identity and "when first seen": never compared
LARGE_DELETE_ROWS = 20


@dataclass(frozen=True)
class TableSpec:
    """One imported table. `key` is its natural key (empty: the whole row is its identity), `refs` the columns that
    hold another imported table's id, `fold` the key columns compared without regard to case."""
    table: str
    policy: str                                    # 'insert' | 'upsert' | 'mirror'
    key: Tuple[str, ...] = ()
    refs: Tuple[Tuple[str, str], ...] = ()
    scope: Optional[str] = None
    fold: Tuple[str, ...] = ()
    aliases: Optional[str] = None                  # "table.alias_column.id_column" naming other keys of a row

    def __post_init__(self):
        if self.policy not in ("insert", "upsert", "mirror"):
            raise ValueError(f"{self.table}: unknown policy {self.policy!r}")

    @property
    def self_refs(self) -> Tuple[str, ...]:
        return tuple(column for column, parent in self.refs if parent == self.table)


def _by_source(table, extra=()):
    return TableSpec(table, "mirror", refs=(("source_id", "sources"),) + extra, scope="source_id")


# Parents before children: a row's refs are translated to live ids through the tables already merged.
CORE_SPECS: Tuple[TableSpec, ...] = (
    TableSpec("subjects", "insert", ("name",), (("parent_id", "subjects"), ("replaced_by_subject_id", "subjects")),
              aliases="subject_aliases.alias.subject_id"),
    TableSpec("authors", "insert", ("name",)),
    TableSpec("publishers", "insert", ("name",)),
    TableSpec("sources", "upsert", ("citekey",), (("publisher_id", "publishers"),)),
    _by_source("source_authors", (("author_id", "authors"),)),
    _by_source("source_relations", (("related_source_id", "sources"),)),
    _by_source("source_identifiers"),
    _by_source("source_identifier_conflicts", (("owner_source_id", "sources"),)),
    TableSpec("vault_files", "upsert", ("path",)),
)


class RefreshError(Exception):
    """A refresh cannot run or would do harm; the live database is left as it was."""


@dataclass(frozen=True)
class TablePlan:
    inserts: Tuple[Row, ...]
    updates: Tuple[Tuple[Row, Dict[str, Any]], ...]     # (live row, changed columns)
    deletes: Tuple[Row, ...]
    matched: Mapping[Any, Any]                          # scratch id -> live id, for rows already there
    in_scope: int = 0

    @property
    def large_delete(self) -> bool:
        return len(self.deletes) > LARGE_DELETE_ROWS and len(self.deletes) * 2 > self.in_scope


def translate(spec: TableSpec, rows: Sequence[Row], ids: Mapping[str, Mapping[Any, Any]]) -> List[Dict[str, Any]]:
    """`rows` of the scratch build with every ref to another table turned into the live id. Refs to the table itself
    stay as they are: its ids are not known until it is merged."""
    out = []
    for row in rows:
        new = dict(row)
        for column, parent in spec.refs:
            if parent == spec.table or new.get(column) is None:
                continue
            if new[column] not in ids.get(parent, {}):
                raise RefreshError(f"{spec.table}.{column} names a {parent} row the scratch build does not have")
            new[column] = ids[parent][new[column]]
        out.append(new)
    return out


def _content(spec: TableSpec, row: Row) -> Tuple:
    skip = IGNORED | set(spec.self_refs)
    return tuple(sorted((k, v) for k, v in row.items() if k not in skip))


def _key(spec: TableSpec, row: Row) -> Tuple:
    values = tuple(row.get(c) for c in spec.key)
    if not spec.key or any(v is None for v in values):
        return ("row", _content(spec, row))
    return ("key", tuple(v.casefold() if c in spec.fold and isinstance(v, str) else v for c, v in zip(spec.key, values)))


def plan_table(spec: TableSpec, live: Sequence[Row], staged: Sequence[Row],
               aliases: Mapping[str, Any] = {}) -> TablePlan:
    """What brings `live` up to date with `staged` (already translated). `aliases` maps another name of a live row
    to its id."""
    waiting: Dict[Tuple, List[Row]] = {}
    for row in live:
        waiting.setdefault(_key(spec, row), []).append(row)
    by_id = {row["id"]: row for row in live if "id" in row}
    inserts, updates, matched = [], [], {}
    used = set()
    for row in staged:
        candidates = waiting.get(_key(spec, row))
        found = candidates.pop(0) if candidates else None
        if found is None and spec.aliases and len(spec.key) == 1:
            name = str(row.get(spec.key[0]))
            if name in aliases:
                found = by_id.get(aliases[name])
        if found is None:
            inserts.append(row)
            continue
        used.add(found["_rowid"])
        if "id" in row:
            matched[row["id"]] = found["id"]
        if spec.policy != "insert":
            skip = IGNORED | set(spec.self_refs) | set(spec.key)
            changed = {k: v for k, v in row.items() if k not in skip and found.get(k) != v}
            if changed:
                updates.append((found, changed))
    deletes: List[Row] = []
    in_scope = 0
    if spec.policy == "mirror" and staged:
        mine, column = list(live), spec.scope
        if column:
            covered = {row[column] for row in staged if row[column] is not None}
            mine = [row for row in live if row[column] in covered]
        in_scope = len(mine)
        deletes = [row for row in mine if row["_rowid"] not in used]
    return TablePlan(tuple(inserts), tuple(updates), tuple(deletes), matched, in_scope)
