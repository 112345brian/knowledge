"""Rebuild the knowledge database: the use case behind `know build`.

Application ring (tach layer `application`): it orchestrates the build through ports and imports no adapter.

It owns the ORDER (schema, each step in registry order, provenance, finalize), the FAILURE NAMING (every stage
that can fail raises `BuildError(stage)`), the ATOMIC PUBLICATION (a full build in a temp file next to the live
database, then one replace: a failure anywhere before it leaves the previous knowledge.db byte-identical), the
BACKUP LIFECYCLE (a unique name per backup, never overwritten, only the newest `KEEP_BACKUPS` kept) and the
LEFTOVER SWEEP before a rebuild, the
NORMAL-DB GENERATION after publication (a failure there keeps the new knowledge.db and removes the old
knowledge-normal.db, which could hold a fact that has since become private).

It never prints or exits: progress goes to the `emit` callable the driving adapter passes, and the outcome is
returned. Everything it touches is a port: files (`build_files_port`), a session and step registry, provenance
and outputs (`build_port`), the clock and the locations.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass
from typing import Callable, Optional, Sequence, Tuple

from knowledge.build import build_rules
from knowledge.database import migration_rules
from knowledge.build.build_files_port import BuildFiles
from knowledge.build.build_port import BuildOutputs, NormalBuild, ProvenanceReader, SessionFactory, StepRegistry, StepResult
from knowledge.build.build_rules import BuildError, NormalBuildError
from knowledge.base.clock_port import Clock
from knowledge.build.client_registry import ClientSources
from knowledge.base.locations import Locations

MAX_BACKUP_ATTEMPTS = 10_000

Emit = Callable[[str], None]


@dataclass(frozen=True)
class BuildDeps:
    """Everything this service reaches the world through; the composition root supplies each one."""
    files: BuildFiles
    clock: Clock
    locations: Locations
    sessions: SessionFactory
    steps: StepRegistry
    provenance: ProvenanceReader
    outputs: BuildOutputs
    clients: ClientSources      # the client sources registered by the client directory's bootstrap


@dataclass(frozen=True)
class BuildOutcome:
    """What a rebuild or check did. `live_path` is None for a check; `backup_path` None when there was no
    previous database; `normal` is the normal-only database that was built."""
    live_path: Optional[str]
    backup_path: Optional[str]
    pruned: Tuple[str, ...]
    report: Tuple[str, ...]
    normal: Optional[NormalBuild]
    steps: Tuple[StepResult, ...]


def _quiet(message: str) -> None:
    pass


def build_database(deps, target_path, sources=None, emit: Emit = _quiet) -> Tuple[StepResult, ...]:
    """Build a fresh database at `target_path`: the core schema and steps plus the client `sources` (default: the
    ones these locations enable). A failing stage raises BuildError(stage); the file at `target_path` is then
    incomplete and the caller removes it (`build_to_temp` does)."""
    locations = deps.locations
    clients = deps.clients
    sources = clients.check(locations.client_sources if sources is None else sources)
    emit(clients.note(sources))
    missing = clients.missing_inputs(sources, locations.client_inputs)
    if missing:
        raise BuildError("config", "client source(s) enabled without their input file: " +
                         ", ".join(f"{src} needs {name.lower()}" for src, name in missing) + " (set it under [client_inputs] in the config file)")
    _refuse_to_write_into_the_truth(deps.files, target_path)
    deps.files.remove_if_exists(target_path)
    try:
        session = deps.sessions.open(target_path)
    except Exception as e:
        raise BuildError("open", e) from e
    results = []
    try:
        try:
            session.apply_schema(sources)
        except Exception as e:
            raise BuildError("schema", e) from e
        for step in deps.steps.order(sources):
            try:
                results.append(deps.steps.run(step, session))
            except Exception as e:
                raise BuildError(step, e) from e
        try:
            built_at = deps.clock.now_iso()
            provenance = deps.provenance.read(session.con)
            deps.provenance.write(session.con, provenance, built_at, deps.clock.now_iso())
            session.unit_of_work.commit()
        except Exception as e:
            raise BuildError("build_info", e) from e
        try:
            session.optimize()
        except Exception as e:
            raise BuildError("finalize", e) from e
    finally:
        session.close()
    return tuple(results)


def build_to_temp(deps, directory, emit: Emit = _quiet) -> Tuple[str, Tuple[StepResult, ...]]:
    """Build into a fresh, uniquely named temp file in `directory`; return (its path, the step results). On any
    failure the temp file and its sidecars are removed and the error propagates."""
    tmp = deps.files.join(directory, build_rules.BUILDING_PREFIX + deps.files.unique_token())
    deps.files.create_exclusive(tmp)
    try:
        return tmp, build_database(deps, tmp, emit=emit)
    except BaseException:
        build_rules.remove_db_files(deps.files.remove_if_exists, tmp)
        raise


def _claim_backup_path(files, backup_dir, name) -> str:
    """A path in `backup_dir` that did not exist, claimed (created empty) so another build cannot take it too."""
    first = build_rules.next_backup_attempt(name, files.listdir(backup_dir))
    for attempt in range(first, first + MAX_BACKUP_ATTEMPTS):
        path = files.join(backup_dir, build_rules.backup_candidate(name, attempt))
        try:
            files.create_exclusive(path)
            return path
        except FileExistsError:
            continue
    raise FileExistsError(f"no free backup name for {name} after {MAX_BACKUP_ATTEMPTS} attempts")


def _backup(files, live_path, backup_dir, name) -> str:
    """Copy `live_path` to a new backup in `backup_dir`. The copy is made under another name and replaced onto
    the claimed one, so a backup with a real name is always complete; a failure leaves no empty or partial file
    behind (it would count as the newest backup and push a real one out)."""
    files.makedirs(backup_dir)
    path = _claim_backup_path(files, backup_dir, name)
    partial = files.join(backup_dir, build_rules.PARTIAL_BACKUP_PREFIX + files.unique_token())
    try:
        files.copy(live_path, partial)
        files.replace(partial, path)
    except BaseException:
        files.remove_if_exists(partial)
        files.remove_if_exists(path)
        raise
    return path


def _prune(files, backup_dir, emit) -> Tuple[str, ...]:
    """Delete all but the newest backups. Housekeeping after publication: a failure here is a warning, never a
    failed build."""
    removed = []
    try:
        for old in build_rules.backups_to_prune(files.listdir(backup_dir)):
            files.remove(files.join(backup_dir, old))
            removed.append(old)
            emit(f"  pruned old backup {old}")
    except OSError as e:
        emit(f"warning: could not prune old backups: {e}")
    return tuple(removed)


def _sweep_leftovers(deps, emit) -> None:
    """Remove temp files that outlived their build: a killed process leaves them, and a sync client can bring a
    deleted one back. Housekeeping: a failure here is a warning, never a failed build."""
    files, locations = deps.files, deps.locations
    oldest_kept = deps.clock.now().timestamp() - build_rules.LEFTOVER_AGE_SECONDS
    removed = 0
    for directory, prefixes in ((locations.db_dir, (build_rules.BUILDING_PREFIX, build_rules.NORMAL_BUILDING_PREFIX)),
                                (locations.backup_dir, (build_rules.PARTIAL_BACKUP_PREFIX,))):
        try:
            names = [n for n in files.listdir(directory) if n.startswith(prefixes)]
        except FileNotFoundError:
            continue    # no backup folder yet
        except OSError as e:
            emit(f"warning: could not look for leftover temp files in {directory}: {e}")
            continue
        for name in names:
            path = files.join(directory, name)
            try:
                if files.modified_time(path) < oldest_kept:
                    files.remove(path)
                    removed += 1
            except FileNotFoundError:
                pass
            except OSError as e:
                emit(f"warning: could not remove leftover temp file {path}: {e}")
    if removed:
        emit(f"  removed {removed} leftover temp files")


def _refuse_to_write_into_the_truth(files, path) -> None:
    """A build writes into `path`: never one that is marked as the source of truth."""
    if files.application_id(path) == migration_rules.LIVE_APPLICATION_ID:
        raise BuildError("migrated", f"{path} is the source of truth, not a build of the files; nothing was replaced. "
                                     "Change its schema with `know db migrate`")


def _refuse_if_migrated(files, locations) -> None:
    """A database that is the source of truth holds writes no file has: a build must never swap it out, nor put a
    build of the files where a missing or damaged one should be."""
    live = locations.db_path
    marked = [m for m in locations.live_markers if files.exists(m)]
    try:
        truth = migration_rules.database_is_the_truth(files.application_id(live), marked, live)
    except migration_rules.LiveDatabaseError as e:
        raise BuildError("migrated", str(e)) from e
    if truth:
        _refuse_to_write_into_the_truth(files, live)


def _publish(deps, tmp, emit) -> Tuple[Optional[str], Tuple[str, ...]]:
    """Swap the finished `tmp` in as the live database: back up the previous one, then one replace. Returns
    (backup path or None, pruned names). A failure removes `tmp` and leaves the live file as it was."""
    files, live, backup_dir = deps.files, deps.locations.db_path, deps.locations.backup_dir
    backup = None
    try:
        _refuse_if_migrated(files, deps.locations)      # again: it may have been migrated while this build ran
        if files.exists(live):
            try:
                backup = _backup(files, live, backup_dir, build_rules.backup_name(deps.clock.now()))
            except Exception as e:
                raise BuildError("backup", e) from e
            emit(f"Backed up existing DB to {backup}")
        try:
            files.replace(tmp, live)
        except Exception as e:
            raise BuildError("publish", e) from e
    except BaseException:
        build_rules.remove_db_files(files.remove_if_exists, tmp)
        raise
    return backup, (_prune(files, backup_dir, emit) if backup else ())


def rebuild(deps, emit: Emit = _quiet) -> BuildOutcome:
    """Rebuild knowledge.db in place (see the module docstring). Raises BuildError for a failure before the swap
    (the previous knowledge.db is untouched) and NormalBuildError for one after it (the new knowledge.db stays,
    knowledge-normal.db is gone)."""
    files, locations = deps.files, deps.locations
    files.makedirs(locations.db_dir)
    _refuse_if_migrated(files, locations)
    emit(f"Rebuilding {locations.db_path}...")
    _sweep_leftovers(deps, emit)
    tmp, steps = build_to_temp(deps, locations.db_dir, emit)
    backup, pruned = _publish(deps, tmp, emit)
    try:
        report = tuple(deps.outputs.report(locations.db_path))
    except Exception:
        report = ()    # the report is a courtesy: the database is in place and still gets its normal build
    for line in report:
        emit(line)
    # The main build is done and stays in place whatever happens here.
    try:
        normal = deps.outputs.build_normal(locations.db_path, locations.db_dir)
    except BaseException as e:
        deps.outputs.discard_normal(locations.db_dir)
        if isinstance(e, Exception):
            raise NormalBuildError(e, published=True) from e
        raise
    emit(f"Built {normal.path} (leak test passed)")
    emit(normal.summary)
    return BuildOutcome(locations.db_path, backup, pruned, report, normal, steps)


def check(deps, emit: Emit = _quiet) -> BuildOutcome:
    """Build into a throwaway file and a throwaway normal db, report, and touch nothing that exists: the live
    database, its backups and its directory are never read or written."""
    files = deps.files
    emit("Building into a temp file (live DB untouched)...")
    tmp, steps = build_to_temp(deps, files.system_temp_dir(), emit)
    try:
        try:
            report = tuple(deps.outputs.report(tmp))
            for line in report:
                emit(line)
            with files.temporary_directory() as directory:
                emit("Normal-only DB (temp):")
                normal = deps.outputs.build_normal(tmp, directory)
                emit(f"Built {normal.path} (leak test passed)")
                emit(normal.summary)
        except Exception as e:
            raise NormalBuildError(e, published=False) from e
    finally:
        build_rules.remove_db_files(files.remove_if_exists, tmp)
    return BuildOutcome(None, None, (), report, normal, steps)
