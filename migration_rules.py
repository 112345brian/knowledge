"""Schema migrations of a migrated database, the rules. Domain-services ring (tach layer `domain_services`): pure.

A database built from files is migrated by rebuilding it. One that is the source of truth
(docs/db-source-of-truth.md) cannot be rebuilt, so every schema change also needs a numbered step here: bump
`PRAGMA user_version` in schema.sql and add `MIGRATIONS[that number]` = the SQL statements that take a database from
the number before. tests/test_migrations.py migrates the frozen oldest schema and compares it with schema.sql.
"""

__arbor__ = {"ring": "domain_services"}

from typing import List, Mapping, Sequence, Tuple

from build_rules import LIVE_APPLICATION_ID

OLDEST_SUPPORTED = 4    # the schema version when the first database could be migrated
MIGRATIONS: Mapping[int, Sequence[str]] = {
    5: ("""CREATE TABLE fact_metric_links (
    fact_id         INTEGER NOT NULL REFERENCES facts(id) ON DELETE CASCADE,
    metric_key      TEXT NOT NULL,
    PRIMARY KEY (fact_id, metric_key)
)""",),
    6: ("ALTER TABLE subjects ADD COLUMN listed INTEGER NOT NULL DEFAULT 0 CHECK (listed IN (0,1))",),
}


class MigrationError(Exception):
    """A migration cannot run or did not apply; the message says why."""


def target_version(steps: Mapping[int, Sequence[str]] = MIGRATIONS) -> int:
    """The schema version the steps lead to."""
    return max(steps, default=OLDEST_SUPPORTED)


def plan(application_id: int, version: int, steps: Mapping[int, Sequence[str]] = MIGRATIONS) -> List[Tuple[int, Sequence[str]]]:
    """The (version, statements) to apply, in order, to a database with this mark and schema version. Raises
    MigrationError for one that may not be migrated."""
    if application_id != LIVE_APPLICATION_ID:
        raise MigrationError("this database is built from files: rebuild it (`knowledge.py build`) instead")
    target = target_version(steps)
    if version < OLDEST_SUPPORTED:
        raise MigrationError(f"schema version {version} is older than the oldest supported, {OLDEST_SUPPORTED}")
    if version > target:
        raise MigrationError(f"schema version {version} is newer than this code knows ({target}); update the code")
    wanted = range(version + 1, target + 1)
    missing = [n for n in wanted if n not in steps]
    if missing:
        raise MigrationError("there is no migration to schema version " + ", ".join(map(str, missing)))
    return [(n, steps[n]) for n in wanted]
