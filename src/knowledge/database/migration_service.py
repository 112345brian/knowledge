"""Migrating the schema of a migrated database: the use case. Application ring (tach layer `application`).

The order: decide what to apply, take a snapshot (never pruned here: it is the way back), then apply one step at a
time, each all or nothing. A step that fails leaves the database at the version before it.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass
from typing import Mapping, Sequence

from knowledge.database import migration_rules as rules
from knowledge.database import snapshot_service
from knowledge.base.clock_port import Clock
from knowledge.database.snapshot_port import SchemaMigrations, Snapshots
from knowledge.database.snapshot_service import SnapshotDeps


@dataclass(frozen=True)
class MigrationDeps:
    """Everything this service reaches the world through; the composition root supplies each one."""
    migrations: SchemaMigrations
    snapshots: Snapshots
    clock: Clock


@dataclass(frozen=True)
class MigrationResult:
    """The schema versions before and after, and the snapshot taken first ("" when there was nothing to apply)."""
    before: int
    after: int
    snapshot: str


def migrate_database(deps: MigrationDeps, steps: Mapping[int, Sequence[str]] = rules.MIGRATIONS) -> MigrationResult:
    """Bring the database's schema up to date. Raises MigrationError when it may not or could not be done."""
    before = deps.migrations.user_version()
    plan = rules.plan(deps.migrations.application_id(), before, steps)
    if not plan:
        return MigrationResult(before, before, "")
    snapshot = snapshot_service.take_snapshot(SnapshotDeps(deps.snapshots, deps.clock), prune=False)
    for version, statements in plan:
        deps.migrations.apply(version, statements)
    return MigrationResult(before, plan[-1][0], snapshot.path)
