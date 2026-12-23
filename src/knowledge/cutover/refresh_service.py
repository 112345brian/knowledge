"""Bringing the imported tables of the live (source of truth) database up to date with the input files: the use case.
Application ring (tach layer `application`).

The order: refuse a database that is not marked live; build the files into a scratch database; snapshot the live one;
merge table by table in one transaction (see `refresh_rules`), re-apply the privacy rules and re-derive links; then
rebuild knowledge-normal.db, removing it if that fails. The caller holds the rebuild lock.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass
from typing import Dict, Sequence, Tuple

from knowledge.cutover import refresh_rules as rules
from knowledge.database import snapshot_service
from knowledge.build.build_port import BuildOutputs
from knowledge.build.build_rules import NormalBuildError
from knowledge.database.migration_rules import LIVE_APPLICATION_ID
from knowledge.base.clock_port import Clock
from knowledge.privacy.privacy_rules_port import Rules
from knowledge.cutover.refresh_port import RefreshSession, RefreshStore, ScratchBuild
from knowledge.database.snapshot_port import Snapshots
from knowledge.database.snapshot_service import SnapshotDeps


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


def _merge(session: RefreshSession, specs: Sequence[rules.TableSpec], allow_large_delete: bool) -> Tuple[TableChange, ...]:
    present = set(session.tables())
    ids: Dict[str, Dict] = {}
    changes = []
    for spec in specs:
        if spec.table not in present:
            continue
        staged = rules.translate(spec, session.scratch_rows(spec.table), ids)
        aliases = session.aliases(spec.aliases) if spec.aliases else {}
        plan = rules.plan_table(spec, session.live_rows(spec.table), staged, aliases)
        if plan.large_delete and not allow_large_delete:
            raise rules.RefreshError(f"{spec.table}: {len(plan.deletes)} of {plan.in_scope} rows would be removed; "
                                     "check the input, or pass --allow-large-delete")
        for row in plan.deletes:
            session.delete(spec.table, row["_rowid"])
        for row, changed in plan.updates:
            session.update(spec.table, row["_rowid"], changed)
        matched = dict(plan.matched)
        added = []
        for row in plan.inserts:
            new_id = session.insert(spec.table, {k: (None if k in spec.self_refs else v) for k, v in row.items()})
            if "id" in row:
                matched[row["id"]] = new_id
            added.append((new_id, row))
        for new_id, row in added:           # refs within the table, now that every row has its id
            own = {c: matched[row[c]] for c in spec.self_refs if row.get(c) is not None}
            if own:
                session.update(spec.table, new_id, own)
        ids[spec.table] = matched
        if plan.inserts or plan.updates or plan.deletes:
            changes.append(TableChange(spec.table, len(plan.inserts), len(plan.updates), len(plan.deletes)))
    return tuple(changes)


def refresh(deps: RefreshDeps, specs: Sequence[rules.TableSpec], derivations: Sequence[str],
            allow_large_delete: bool = False, directory: str = "", db_path: str = "",
            rules_path: str = "") -> RefreshResult:
    """Refresh the live database at `db_path` (knowledge-normal.db goes in `directory`). Raises RefreshError, or
    NormalBuildError when the merge is in place but the normal database could not be rebuilt."""
    if deps.refresh_store.application_id() != LIVE_APPLICATION_ID:
        raise rules.RefreshError("this database is built from files: rebuild it (`know build`) instead")
    privacy_rules = deps.rules.load_rules(rules_path)          # raises on a bad rules file: fail closed
    scratch = deps.scratch.build()
    try:
        snapshot = snapshot_service.take_snapshot(SnapshotDeps(deps.snapshots, deps.clock), prune=False)
        with deps.refresh_store.session(scratch) as session:
            live_version, scratch_version = session.versions()
            if live_version != scratch_version:
                raise rules.RefreshError(f"the database is schema version {live_version}, this code builds "
                                         f"{scratch_version}; run `know db migrate` first")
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
