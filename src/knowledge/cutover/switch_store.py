"""Adapter for `switch_port.SwitchStore` over the database, the data directory's git repository and the build.
Infrastructure ring (tach layer `infrastructure`). The build, the normal-database outputs and the writers' lock are
handed in by the composition root."""

__arbor__ = {"ring": "infrastructure"}

import contextlib
import json
import os
import sqlite3
from contextlib import closing

from knowledge.build import build_rules
from knowledge.database import migration_rules
from knowledge.database import live_schema_store
from knowledge.base import locks
from knowledge.base.private_git_port import PrivateGit, PrivateGitError
from knowledge.database.snapshot_store import SqliteSnapshots
from knowledge.cutover.switch_port import SwitchError, SwitchState

_COUNTED = ("facts", "subjects", "entities", "sources", "claims")


class SwitchFiles:
    """`build` is the build use case, `outputs` the normal database outputs, `write_lock` the lock file every write
    to the data files holds while it asks whether they are still the truth."""

    def __init__(self, locations, build, outputs, files, write_lock, git: PrivateGit, emit=lambda line: None,
                 comparing=lambda: False):
        self._locations, self._build, self._outputs, self._files = locations, build, outputs, files
        self._write_lock, self._git, self._emit = write_lock, git, emit
        self._comparing = comparing

    @contextlib.contextmanager
    def locked(self):
        """The writers' lock, then the rebuild lock."""
        with locks.file_lock(self._write_lock), locks.file_lock(locks.lock_path(self._locations.db_path)):
            yield

    def state(self):
        """The marks as they are now."""
        db = self._locations.db_path
        pending = [db + suffix for suffix in ("-journal", "-wal") if os.path.exists(db + suffix)]
        if pending:
            raise SwitchError(f"{pending[0]} exists: a write to the database was cut off or is still running")
        markers = self._locations.live_markers
        written = tuple(m for m in markers if os.path.exists(m) and not self._record(m).get("pending"))
        return SwitchState(self._files.application_id(db) == migration_rules.LIVE_APPLICATION_ID, written,
                           tuple(m for m in markers if m not in written))

    def _record(self, path):
        try:
            with open(path, encoding="utf-8") as f:
                record = json.load(f)
        except (OSError, ValueError):
            return {}                       # an unreadable marker still counts as one
        return record if isinstance(record, dict) else {}

    def comparing(self):
        """Whether the second database's log is there."""
        return self._comparing()

    def committed_data(self):
        """The data directory's commit; refused unless everything in it is committed."""
        try:
            repo = self._git.find_repo(self._locations.data_dir)
            if repo is None:
                raise SwitchError(f"{self._locations.data_dir} is not in a git repository: switching back needs a "
                                  "commit of the files")
            self._git.ensure_clean_tree(repo)
        except PrivateGitError as e:
            raise SwitchError(str(e)) from e
        commit = self._git.describe_repo(self._locations.data_dir)["commit"]
        if commit is None:
            raise SwitchError(f"{repo} has no commit yet")
        return commit

    def build(self, dry_run):
        """A fresh build in a temporary file."""
        directory = self._files.system_temp_dir() if dry_run else self._locations.db_dir
        self._files.makedirs(directory)
        path, _steps = self._build.build_to_temp(directory, self._emit)
        return path

    def prepare(self, path):
        """Live tables, triggers and the mark; then integrity and reference checks."""
        try:
            live_schema_store.make_live(path, migration_rules.LIVE_APPLICATION_ID)
            with closing(sqlite3.connect(path)) as con:
                problems = [r[0] for r in con.execute("PRAGMA integrity_check") if r[0] != "ok"]
                if problems or con.execute("PRAGMA foreign_key_check").fetchone():
                    raise SwitchError("the new database failed its integrity check: " + "; ".join(problems))
                return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in _COUNTED}
        except sqlite3.Error as e:
            raise SwitchError(f"could not prepare the new database: {e}") from e

    def verify_normal(self, path):
        """A throwaway normal database, leak check included."""
        with self._files.temporary_directory() as directory:
            try:
                self._outputs.build_normal(path, directory)
            except Exception as e:
                raise SwitchError(f"the normal database cannot be built from the new database: {e}") from e

    def _copy(self, name):
        directory = self._locations.snapshot_dir
        snapshots = SqliteSnapshots(self._locations.db_path, directory)
        path = os.path.join(directory, name)
        snapshots.copy_new(self._locations.db_path, path)
        return path

    def keep_previous(self, stamp):
        """The current database, kept under a name pruning never matches."""
        if not os.path.exists(self._locations.db_path):
            return None
        try:
            return self._copy(f"before-switch-{stamp}.db")
        except Exception as e:
            raise SwitchError(f"could not copy the current database aside: {e}") from e

    def mark_pending(self, record):
        """The marker beside the database, flagged as not finished."""
        self._write(self._locations.live_markers[1], {**record, "pending": True})

    def clear_pending(self):
        """Remove the unfinished marker."""
        self._files.remove_if_exists(self._locations.live_markers[1])

    def _write(self, path, record):
        partial = path + ".partial"
        with open(partial, "w", encoding="utf-8", newline="\n") as f:
            json.dump(dict(record), f, indent=2)
            f.write("\n")
        locks.replace_file(partial, path)

    def publish(self, path):
        """One atomic replace."""
        locks.replace_file(path, self._locations.db_path)

    def keep_first(self, stamp):
        """The switched database, copied the same way."""
        try:
            return self._copy(f"after-switch-{stamp}.db")
        except Exception:
            return None

    def write_markers(self, record):
        """Beside the database first, then in the data directory, committed. A marker that survived is copied, so a
        rewrite never loses what the switch recorded."""
        data_marker, db_marker = self._locations.live_markers
        try:
            for path in (db_marker, data_marker):
                if os.path.exists(path):
                    record = self._record(path) or record
                    break
            record = {k: v for k, v in record.items() if k != "pending"}
            for path in (db_marker, data_marker):
                self._write(path, record)
            repo = self._git.find_repo(self._locations.data_dir)
            if repo is not None:
                self._commit(data_marker, repo)
        except (OSError, ValueError, PrivateGitError) as e:
            return (f"the database IS the source of truth, but a marker was not written or committed ({e}). If "
                    f"{data_marker} exists, commit it with git; otherwise fix that and run `know db switch` again")
        return None

    def _commit(self, path, repo):
        try:
            self._git.commit_private_change([path], "switch: the database is the source of truth", repo)
        except PrivateGitError as e:
            if "nothing to commit" not in str(e):       # already committed as it is: nothing to do
                raise

    def build_normal(self):
        """The normal database of the switched database."""
        try:
            self._outputs.build_normal(self._locations.db_path, self._locations.db_dir)
        except Exception as e:
            self._outputs.discard_normal(self._locations.db_dir)
            return f"knowledge-normal.db could not be built and was removed: {e}"
        return None

    def discard(self, path):
        """Remove a temporary build and its sidecars."""
        build_rules.remove_db_files(self._files.remove_if_exists, path)
