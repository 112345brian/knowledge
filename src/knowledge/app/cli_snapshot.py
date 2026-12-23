"""CLI ring (tach layer `cli`): `know db migrate | snapshot | snapshots | restore | restore-tables` (CLI-first rule #34).

`snapshot` takes a verified, consistent copy of the database (SQLite's backup API, never a plain file copy) into the
snapshot directory (default: `snapshots/` beside the database) and keeps the newest N. `restore` copies a snapshot to
a NEW file and never overwrites; to replace the live database, move the old one away yourself and restore into its
place. `restore-tables` replaces chosen tables INSIDE an existing database from a snapshot file or an export folder, in
one transaction, after a safety snapshot, and refuses (changing nothing) if that would leave dangling references.
"""

__arbor__ = {"ring": "cli"}

import sys
from typing import List, Optional

import typer

from knowledge.database import migration_rules
from knowledge.privacy import privacy
from knowledge.database import snapshot_rules
from knowledge.database import export_rules
from knowledge.cutover import refresh_rules
from knowledge.build.build_rules import BuildError
from knowledge.app.cli_export import DB_HELP, fail

SNAP_DIR_HELP = "Snapshot directory (default: snapshots/ beside the database)."


def cmd_snapshot(ctx: typer.Context, db: Optional[str] = typer.Option(None, "--db", help=DB_HELP),
                 directory: Optional[str] = typer.Option(None, "--dir", help=SNAP_DIR_HELP),
                 keep: int = typer.Option(snapshot_rules.DEFAULT_KEEP, "--keep", help="How many snapshots to keep.")):
    """Take a snapshot and print its path (and any pruned or warned about)."""
    try:
        result = ctx.obj.db_snapshots(db, directory).take_snapshot(keep)
    except (snapshot_rules.SnapshotError, OSError) as e:
        fail(str(e))
    print(result.path)
    for name in result.pruned:
        print(f"pruned {name}")
    if result.warning:
        print(f"warning: {result.warning}", file=sys.stderr)


def cmd_snapshots(ctx: typer.Context, db: Optional[str] = typer.Option(None, "--db", help=DB_HELP),
                  directory: Optional[str] = typer.Option(None, "--dir", help=SNAP_DIR_HELP)):
    """Print the snapshot names, newest first."""
    for name in ctx.obj.db_snapshots(db, directory).list_snapshots():
        print(name)


def cmd_restore(ctx: typer.Context, source: str = typer.Option(..., "--from", help="The snapshot (or any database file) to copy."),
                into: str = typer.Option(..., "--into", help="Path of the new database file.")):
    """Verify the snapshot and copy it to a new file."""
    try:
        version = ctx.obj.db_snapshots().restore_snapshot(source, into)
    except (snapshot_rules.SnapshotError, OSError) as e:
        fail(str(e))
    print(f"restored {source} to {into} (schema version {version})")


def cmd_switch(ctx: typer.Context,
               dry_run: bool = typer.Option(False, "--dry-run", help="Build and check the new database, then keep nothing.")):
    """Build afresh, switch, and say what was kept."""
    result = ctx.obj.db_switch(lambda line: print(line, file=sys.stderr)).switch_database(dry_run)
    if result.refused is not None:
        fail(result.refused)
    counts = ", ".join(f"{n} {name}" for name, n in result.counts.items())
    if result.finished_earlier:
        print("would write the missing markers" if dry_run else "the database was already switched; wrote the missing markers")
    elif dry_run:
        print(f"dry run: a switch would make a fresh build of commit {result.data_commit} the source of truth ({counts}). "
              "Nothing was changed.")
    else:
        print(f"Switched: the database is the source of truth ({counts}), built from commit {result.data_commit}.")
        if result.previous:
            print(f"The database it replaced: {result.previous}")
        if result.first:
            print(f"A copy of the new one: {result.first}")
    for problem in result.problems:
        print(f"error: {problem}", file=sys.stderr)
    if result.problems:
        raise typer.Exit(3)


def _print_differences(differences, here, there):
    for name, only_here, only_there in differences:
        print(f"differs: {name}")
        for label, keys in ((here, only_here), (there, only_there)):
            if keys:
                print(f"  only {label}: {', '.join(keys[:10])}{' ...' if len(keys) > 10 else ''}")


def cmd_compare_start(ctx: typer.Context):
    """Build the second database and say where it is."""
    result = ctx.obj.db_compare(lambda line: print(line, file=sys.stderr)).start()
    if result.refused is not None:
        fail(result.refused)
    print(f"side-by-side period started {result.started_at}; the files are still the source of truth")


def cmd_compare(ctx: typer.Context):
    """Report the period."""
    result = ctx.obj.db_compare(lambda line: print(line, file=sys.stderr)).compare()
    if result.refused is not None:
        fail(result.refused)
    print(f"started {result.started_at}: {result.days} day(s), {result.writes} write(s), "
          f"{len(result.failures)} failure(s), {len(result.differences)} kind(s) of difference")
    for failure in result.failures[:20]:
        print(f"failed: {failure}")
    _print_differences(result.differences, "in the second database", "in a fresh build")
    print("ready to switch" if result.ready else "not ready to switch (wanted: 14 days, 50 writes, nothing failed or differing)")
    if result.failures or result.differences:
        raise typer.Exit(1)


def cmd_compare_stop(ctx: typer.Context):
    """Remove the second database."""
    result = ctx.obj.db_compare().stop()
    if result.refused is not None:
        fail(result.refused)
    print("side-by-side period ended; the second database is removed")


def cmd_switch_back(ctx: typer.Context,
                    dry_run: bool = typer.Option(False, "--dry-run", help="Say what would be written and lost, and change nothing."),
                    accept: bool = typer.Option(False, "--accept-differences", help="Go back although a build of the files would differ. Never overrides a private fact becoming visible.")):
    """Write the database's changes into the files and go back to them."""
    result = ctx.obj.db_switch_back(lambda line: print(line, file=sys.stderr)).switch_back(dry_run, accept)
    if result.refused is not None:
        fail(result.refused)
    if result.written:
        print(("would write " if dry_run else "wrote ") + ", ".join(f"{n} {what}" for what, n in result.written.items()))
    _print_differences(result.differences, "in the database", "in a build of the files")
    if dry_run:
        print("dry run: nothing was changed")
    elif result.done:
        print("the files are the source of truth again" + (f" (commit {result.commit})" if result.commit else ""))
        if result.previous:
            print(f"The database as it was: {result.previous}")
    for problem in result.problems:
        print(f"error: {problem}", file=sys.stderr)
    if result.problems:
        raise typer.Exit(3)


def cmd_restore_tables(ctx: typer.Context, table: List[str] = typer.Option(..., "--table", help="A table to replace (repeatable)."),
                       from_snapshot: Optional[str] = typer.Option(None, "--from-snapshot", help="Take the rows from this snapshot file."),
                       from_export: Optional[str] = typer.Option(None, "--from-export", help="Take the rows from this export folder."),
                       db: Optional[str] = typer.Option(None, "--db", help=DB_HELP),
                       snapshot_dir: Optional[str] = typer.Option(None, "--snapshot-dir", help=SNAP_DIR_HELP),
                       dry_run: bool = typer.Option(False, "--dry-run", help="Do everything, then roll back and change nothing.")):
    """Replace the tables and print how many rows each got and where the safety snapshot is."""
    if (from_snapshot is None) == (from_export is None):
        fail("name exactly one source: --from-snapshot FILE or --from-export DIR")
    try:
        api = ctx.obj.db_restore_tables(db, from_snapshot, from_export, snapshot_dir)
        result = (api.restore_tables_from_snapshot if from_snapshot else api.restore_tables_from_export)(table, dry_run)
    except (snapshot_rules.SnapshotError, export_rules.ExportError, OSError) as e:
        fail(str(e))
    for name, rows in result.replaced.items():
        print(f"{name}: {rows}")
    print("dry run: nothing changed" if not result.committed else f"safety snapshot: {result.safety_snapshot}")


def cmd_migrate(ctx: typer.Context, db: Optional[str] = typer.Option(None, "--db", help=DB_HELP),
                snapshot_dir: Optional[str] = typer.Option(None, "--snapshot-dir", help=SNAP_DIR_HELP)):
    """Apply the schema migrations to a database that is the source of truth."""
    try:
        result = ctx.obj.db_migrations(db, snapshot_dir).migrate_database()
    except (migration_rules.MigrationError, snapshot_rules.SnapshotError, OSError) as e:
        fail(str(e))
    if not result.snapshot:
        print(f"already at schema version {result.after}; nothing to do")
    else:
        print(f"migrated from schema version {result.before} to {result.after}; snapshot: {result.snapshot}")


def cmd_refresh(ctx: typer.Context, allow_large_delete: bool = typer.Option(
        False, "--allow-large-delete", help="Allow a merge that removes most of an input's rows.")):
    """Bring the imported tables of the live database up to date with the input files."""
    try:
        result = ctx.obj.db_refresh().refresh_database(allow_large_delete)
    except (refresh_rules.RefreshError, privacy.PrivacyRulesError, snapshot_rules.SnapshotError, BuildError,
            OSError) as e:
        fail(str(e))
    for change in result.changes:
        print(f"  {change.table}: +{change.added} ~{change.changed} -{change.removed}")
    if not result.changes:
        print("imported data already up to date")
    if result.raised_private:
        print(f"raised to private: {result.raised_private} fact(s)")
    print(f"snapshot: {result.snapshot}")


def register(db_app: typer.Typer) -> None:
    """Add the snapshot commands to the `db` group."""
    db_app.command("migrate", help="Apply schema migrations to a database that is the source of truth, after a snapshot.")(cmd_migrate)
    db_app.command("refresh", help="Merge the input files into a database that is the source of truth, after a snapshot.")(cmd_refresh)
    db_app.command("snapshot", help="Take a verified snapshot of the database and keep only the newest ones.")(cmd_snapshot)
    db_app.command("snapshots", help="List the snapshots, newest first.")(cmd_snapshots)
    db_app.command("switch", help="Make a fresh build of the files the source of truth, after copying the current database aside. The files stop being written.")(cmd_switch)
    db_app.command("compare-start", help="Start a side-by-side period: the files stay the truth and a second database receives every write.")(cmd_compare_start)
    db_app.command("compare", help="Compare the second database with a fresh build and report the period so far.")(cmd_compare)
    db_app.command("compare-stop", help="End the side-by-side period and remove the second database.")(cmd_compare_stop)
    db_app.command("switch-back", help="Write what the database received since the switch into the files and make them the source of truth again.")(cmd_switch_back)
    db_app.command("restore", help="Copy a snapshot to a NEW database file. Never overwrites.")(cmd_restore)
    db_app.command("restore-tables", help="Replace chosen tables inside an existing database from a snapshot or an export folder, in one transaction.")(cmd_restore_tables)
