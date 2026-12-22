"""Bringing the imported tables of the live (source of truth) database up to date with the input files: the use case.
Application ring (tach layer `application`).

The order: refuse a database that is not marked live; build the files into a scratch database; snapshot the live one;
merge table by table in one transaction (see `refresh_rules`), re-apply the privacy rules and re-derive links; then
rebuild knowledge-normal.db, removing it if that fails. The caller holds the rebuild lock.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass, replace
from typing import Dict, Sequence, Tuple

import refresh_rules as rules
import snapshot_service
from build_port import BuildOutputs
from build_rules import LIVE_APPLICATION_ID, NormalBuildError
from clock_port import Clock
from privacy_rules_port import Rules
from refresh_port import RefreshSession, RefreshStore, ScratchBuild
from snapshot_port import Snapshots
from snapshot_service import SnapshotDeps


@dataclass(frozen=True)
class RefreshDeps:
    refresh_store: RefreshStore
    scratch: ScratchBuild
    snapshots: Snapshots
    clock: Clock
    outputs: BuildOutputs
    rules: Rules


@dataclass(frozen=True)
class TableChange:
    table: str
    added: int
    changed: int
    removed: int


@dataclass(frozen=True)
class RefreshResult:
    changes: Tuple[TableChange, ...]     # only the tables that changed
    raised_private: int
    snapshot: str


def _subject_names(session: RefreshSession) -> Dict[int, list]:
    """Scratch subject id -> its aliases in the scratch build."""
    names: Dict[int, list] = {}
    for row in session.scratch_rows("subject_aliases"):
        names.setdefault(row["subject_id"], []).append(row["alias"])
    return names


def _merge(session: RefreshSession, specs: Sequence[rules.TableSpec], allow_large_delete: bool) -> Tuple[TableChange, ...]:
    present = set(session.tables())
    ids: Dict[str, Dict] = {}
    changes = []
    hierarchy = {"subjects", "subject_aliases"} <= present and rules.has_hierarchy(session.scratch_rows("subjects"))
    for spec in specs:
        if spec.table not in present:
            continue
        if not hierarchy and spec.table == "subjects":
            spec = replace(spec, policy="insert")
        if not hierarchy and spec.table == "subject_aliases":
            continue
        staged = rules.translate(spec, session.scratch_rows(spec.table), ids)
        aliases = session.aliases(spec.aliases) if spec.aliases else {}
        former = _subject_names(session) if spec.aliases and hierarchy else {}
        owners = [live_id for column, parent in spec.refs if column == spec.owner for live_id in ids[parent].values()]
        live = session.live_rows(spec.table)
        plan = rules.plan_table(spec, live, staged, aliases, former, owners)
        if spec.table == "subjects" and hierarchy:
            _refuse_vanished_subjects(session, plan, live)
        if plan.large_delete and not allow_large_delete:
            raise rules.RefreshError(f"{spec.table}: {len(plan.deletes)} of {plan.in_scope} rows would be removed; "
                                     "check the input, or pass --allow-large-delete")
        if spec.table == "subject_aliases":
            _refuse_alias_of_a_subject(session, plan)
        for row in plan.deletes:
            session.delete(spec.table, row["_rowid"])
        if spec.table == "subjects" and hierarchy:
            _free_names(session, plan)
        own_changes = []
        if spec.self_refs and spec.policy != "insert":
            # refs that will change are cleared first, so no half-updated row breaks a constraint between columns
            known = {**plan.matched, **{row["id"]: ("new", row["id"]) for row in plan.inserts if "id" in row}}
            for row, changed in rules.self_ref_changes(spec, plan, known):
                session.update(spec.table, row["_rowid"], {c: None for c in changed})
        for row, changed in plan.updates:
            session.update(spec.table, row["_rowid"], changed)
        matched = dict(plan.matched)
        added = []
        for row in plan.inserts:
            new_id = session.insert(spec.table, {k: (None if k in spec.self_refs else v) for k, v in row.items()})
            if "id" in row:
                matched[row["id"]] = new_id
            added.append((new_id, row))
        if spec.self_refs:
            own_changes = rules.self_ref_changes(spec, plan, matched)
            for row, changed in own_changes:
                session.update(spec.table, row["_rowid"], changed)
        for new_id, row in added:           # refs within the table, now that every row has its id
            own = {c: matched[row[c]] for c in spec.self_refs if row.get(c) is not None}
            if own:
                session.update(spec.table, new_id, own)
        ids[spec.table] = matched
        changed_rows = {row["_rowid"] for row, _ in (*plan.updates, *own_changes)}
        if plan.inserts or changed_rows or plan.deletes:
            changes.append(TableChange(spec.table, len(plan.inserts), len(changed_rows), len(plan.deletes)))
    return tuple(changes)


def _refuse_vanished_subjects(session: RefreshSession, plan: rules.TablePlan, live) -> None:
    now_aliases = {row["alias"] for row in session.scratch_rows("subject_aliases")}
    gone = rules.vanished_subjects(plan, live, session.subjects_with_facts(), now_aliases)
    if gone:
        names = ", ".join(map(repr, gone))
        raise rules.RefreshError(f"subjects.json no longer lists {names}, which still has facts; add the old name as "
                                 "an alias of the new one, or restore its entry. Nothing was changed")


def _free_names(session: RefreshSession, plan: rules.TablePlan) -> None:
    """Drop the live aliases that are about to be subjects of their own (the schema refuses both at once)."""
    new = {row["name"] for row in plan.inserts}
    for row in session.live_rows("subject_aliases"):
        if row["alias"] in new:
            session.delete("subject_aliases", row["_rowid"])


def _refuse_alias_of_a_subject(session: RefreshSession, plan: rules.TablePlan) -> None:
    """Two live subjects merged into one in subjects.json: the facts of the dropped one would keep their subject, so
    nothing is changed rather than leaving them outside the other's privacy."""
    names = {row["name"] for row in session.live_rows("subjects")}
    for row in plan.inserts:
        if row["alias"] in names:
            raise rules.RefreshError(f"subjects.json makes {row['alias']!r} an alias, but the database still has a "
                                     "subject of that name; a refresh cannot merge two subjects")


def refresh(deps: RefreshDeps, specs: Sequence[rules.TableSpec], derivations: Sequence[str],
            allow_large_delete: bool = False, directory: str = "", db_path: str = "",
            rules_path: str = "") -> RefreshResult:
    """Refresh the live database at `db_path` (knowledge-normal.db goes in `directory`). Raises RefreshError, or
    NormalBuildError when the merge is in place but the normal database could not be rebuilt."""
    if deps.refresh_store.application_id() != LIVE_APPLICATION_ID:
        raise rules.RefreshError("this database is built from files: rebuild it (`knowledge.py build`) instead")
    privacy_rules = deps.rules.load_rules(rules_path)          # raises on a bad rules file: fail closed
    scratch = deps.scratch.build()
    try:
        snapshot = snapshot_service.take_snapshot(SnapshotDeps(deps.snapshots, deps.clock), prune=False)
        with deps.refresh_store.session(scratch) as session:
            live_version, scratch_version = session.versions()
            if live_version != scratch_version:
                raise rules.RefreshError(f"the database is schema version {live_version}, this code builds "
                                         f"{scratch_version}; run `knowledge.py db migrate` first")
            changes = _merge(session, specs, allow_large_delete)
            for statement in derivations:
                session.derive(statement)
            raised = session.apply_privacy(privacy_rules)
            if session.broken_references():
                raise rules.RefreshError("the merge would leave rows pointing at nothing; nothing was changed")
    finally:
        deps.scratch.discard(scratch)
    try:
        deps.outputs.build_normal(db_path, directory)
    except BaseException as e:
        deps.outputs.discard_normal(directory)
        if isinstance(e, Exception):
            raise NormalBuildError(e, published=True) from e
        raise
    return RefreshResult(changes, raised, snapshot.path)
