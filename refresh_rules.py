"""Merging a freshly built database into the one that is the source of truth: the rules. Domain-services ring: pure.

A refresh builds a scratch database from the input files with the ordinary importers, then brings the IMPORTED tables
of the live database up to date with it. Curated tables (facts and their history, claims, entities, citations) have no
spec here, so nothing a refresh does can touch them.

Policies: `insert` adds what is missing and never changes or removes; `upsert` also updates a matched row; `mirror`
also removes a live row the scratch build no longer has, but only inside the scope that build speaks for (the values
of `scope` it holds, the rows of every `owner` it has, or the whole table when it has rows and neither). An input
that yields nothing therefore removes nothing. A live row holding a `unique` value the scratch build gives to
another row is removed wherever it is: the value has moved.
"""

__arbor__ = {"ring": "domain_services"}

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

Row = Mapping[str, Any]

# identity, "when first seen", and subjects.private (the privacy floor writes it): never compared
IGNORED = frozenset({"_rowid", "id", "date_added", "created_at", "private"})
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
    owner: Optional[str] = None                    # column naming the row these belong to: its rows are all replaced
    unique: Tuple[str, ...] = ()                   # columns whose values only one row of the table may hold
    moves: Tuple[str, ...] = ()                    # which input a row came from: not part of what the row is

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
    TableSpec("subjects", "upsert", ("name",), (("parent_id", "subjects"), ("replaced_by_subject_id", "subjects")),
              aliases="subject_aliases.alias.subject_id"),
    TableSpec("subject_aliases", "mirror", refs=(("subject_id", "subjects"),), owner="subject_id", unique=("alias",)),
    TableSpec("authors", "insert", ("name",)),
    TableSpec("publishers", "insert", ("name",)),
    TableSpec("sources", "upsert", ("citekey",), (("publisher_id", "publishers"),)),
    _by_source("source_authors", (("author_id", "authors"),)),
    _by_source("source_relations", (("related_source_id", "sources"),)),
    TableSpec("source_identifiers", "mirror", refs=(("source_id", "sources"),), scope="source_id",
              unique=("scheme", "value")),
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
    pairs: Tuple[Tuple[Row, Row], ...] = ()             # (staged row, live row) of every match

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
    skip = IGNORED | set(spec.self_refs) | set(spec.moves)
    return tuple(sorted((k, v) for k, v in row.items() if k not in skip))


def _key(spec: TableSpec, row: Row) -> Tuple:
    values = tuple(row.get(c) for c in spec.key)
    if not spec.key or any(v is None for v in values):
        return ("row", _content(spec, row))
    return ("key", tuple(v.casefold() if c in spec.fold and isinstance(v, str) else v for c, v in zip(spec.key, values)))


def has_hierarchy(subjects: Sequence[Row]) -> bool:
    """Whether the scratch build read a subjects.json that lists anything. If not, a refresh must leave the live
    hierarchy (which privacy inherits through) alone."""
    return any(row.get("listed") for row in subjects)


def vanished_subjects(plan: "TablePlan", live: Sequence[Row], with_facts: set, aliases: set) -> List[str]:
    """Names of the live subjects that subjects.json listed, that have facts, and that it no longer lists: renamed
    without the old name as an alias, or removed. A name now in `aliases` is not one (that is a merge)."""
    kept = {found["id"] for row, found in plan.pairs if row.get("listed")}
    return sorted(row["name"] for row in live
                  if row.get("listed") and row["id"] in with_facts and row["id"] not in kept
                  and row["name"] not in aliases)


def _match(spec: TableSpec, live: Sequence[Row], staged: Sequence[Row], aliases: Mapping[str, Any],
           former: Mapping[Any, Sequence[str]]) -> List[Optional[Row]]:
    """The live row of each staged row, or None. Equal keys first, so an old name never takes the row that still
    carries its own; then a live alias of the row, then a name the staged row now lists as an alias (a rename)."""
    waiting: Dict[Tuple, List[Row]] = {}
    for row in live:
        waiting.setdefault(_key(spec, row), []).append(row)
    found: List[Optional[Row]] = []
    for row in staged:
        candidates = waiting.get(_key(spec, row))
        found.append(candidates.pop(0) if candidates else None)
    if not spec.aliases or len(spec.key) != 1:
        return found
    column = spec.key[0]
    by_id = {row["id"]: row for row in live if "id" in row}
    by_name = {str(row.get(column)): row for row in live}
    used = {row["_rowid"] for row in found if row is not None}
    for i, row in enumerate(staged):
        if found[i] is not None:
            continue
        others = [by_id.get(aliases.get(str(row.get(column))))]
        others += [by_name.get(name) for name in former.get(row.get("id"), ())]
        for other in others:
            if other is not None and other["_rowid"] not in used:
                found[i] = other
                used.add(other["_rowid"])
                break
    return found


def _deletes(spec: TableSpec, live: Sequence[Row], staged: Sequence[Row], used: set,
             owners: Sequence[Any]) -> Tuple[List[Row], int]:
    """The live rows a mirror removes, and how many rows the scratch build speaks for."""
    mine: List[Row] = []
    if spec.owner:
        covered = set(owners)
        mine = [row for row in live if row[spec.owner] in covered]
    elif staged and spec.scope:
        covered = {row[spec.scope] for row in staged if row[spec.scope] is not None}
        mine = [row for row in live if row[spec.scope] in covered]
    elif staged:
        mine = [row for row in live if all(row[c] is not None for c in spec.moves)]
    if spec.unique:
        claimed = {tuple(row[c] for c in spec.unique) for row in staged}
        ids = {row["_rowid"] for row in mine}
        mine += [row for row in live
                 if row["_rowid"] not in ids and row["_rowid"] not in used
                 and tuple(row[c] for c in spec.unique) in claimed]
    return [row for row in mine if row["_rowid"] not in used], len(mine)


def plan_table(spec: TableSpec, live: Sequence[Row], staged: Sequence[Row], aliases: Mapping[str, Any] = {},
               former: Mapping[Any, Sequence[str]] = {}, owners: Sequence[Any] = ()) -> TablePlan:
    """What brings `live` up to date with `staged` (already translated). `aliases` maps another name of a live row
    to its id, `former` a staged id to the other names that row has, and `owners` are the live ids of the rows an
    `owner` column may name."""
    inserts, updates, matched, pairs = [], [], {}, []
    used = set()
    for row, found in zip(staged, _match(spec, live, staged, aliases, former)):
        if found is None:
            inserts.append(row)
            continue
        used.add(found["_rowid"])
        pairs.append((row, found))
        if "id" in row:
            matched[row["id"]] = found["id"]
        if spec.policy != "insert":
            skip = IGNORED | set(spec.self_refs)
            changed = {k: v for k, v in row.items() if k not in skip and found.get(k) != v}
            if changed:
                updates.append((found, changed))
    deletes, in_scope = _deletes(spec, live, staged, used, owners) if spec.policy == "mirror" else ([], 0)
    return TablePlan(tuple(inserts), tuple(updates), tuple(deletes), matched, in_scope, tuple(pairs))


def self_ref_changes(spec: TableSpec, plan: TablePlan, ids: Mapping[Any, Any]) -> List[Tuple[Row, Dict[str, Any]]]:
    """(live row, changed refs) for the matched rows whose refs to their own table differ, once `ids` (scratch id ->
    live id) covers every row, inserted ones included."""
    if spec.policy == "insert":
        return []
    out = []
    for row, found in plan.pairs:
        wanted = {c: None if row.get(c) is None else ids[row[c]] for c in spec.self_refs}
        changed = {c: v for c, v in wanted.items() if found.get(c) != v}
        if changed:
            out.append((found, changed))
    return out
