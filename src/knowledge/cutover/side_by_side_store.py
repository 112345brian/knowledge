"""Adapter for the side-by-side period (docs/db-source-of-truth.md, increment 4): the files are the truth and a second
database, in `shadow/` beside the configured one, receives every write too. Infrastructure ring
(tach layer `infrastructure`). The period is on while `shadow/writes.jsonl` exists; its first line says when it started."""

__arbor__ = {"ring": "infrastructure"}

import contextlib
import dataclasses
import json
import os
import shutil

from knowledge.build import build_rules
from knowledge.database import migration_rules
from knowledge.cutover import compare_store
from knowledge.database import live_schema_store
from knowledge.base import locks

_LOG = "writes.jsonl"


def shadow_locations(locations):
    """`locations` with the second database in place of the configured one."""
    return dataclasses.replace(locations, knowledge_db_dir=os.path.join(str(locations.db_dir), "shadow"))


class Shadow:
    """The second database and its log of writes. A write holds `writing()` from before it reaches the files until
    it has been repeated here, and `active()` is only meaningful inside it."""

    def __init__(self, locations):
        self.locations = shadow_locations(locations)
        self.directory = str(self.locations.db_dir)
        self.db_path = str(self.locations.db_path)
        self._log = os.path.join(self.directory, _LOG)

    @contextlib.contextmanager
    def writing(self):
        """Taken before the files writers' lock, always."""
        with locks.file_lock(locks.lock_path(self._log)):
            yield

    def active(self):
        """Whether the period is on."""
        return os.path.exists(self._log)

    def record(self, kind, error=None):
        """One write, or one failure to repeat it."""
        self._append({"kind": kind, "error": error})

    def replay(self, kind, action):
        """Repeat one write here with `action()`, which returns why it failed or None. Never raises: the files are
        the truth and their write has already happened."""
        try:
            error = action()
        except Exception as e:
            error = str(e) or type(e).__name__
        with contextlib.suppress(OSError):
            self.record(kind, error)

    def _append(self, line):
        with open(self._log, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")

    def log(self):
        """The lines of the log, oldest first."""
        with open(self._log, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def directory_for_build(self):
        """An empty directory for the second database."""
        shutil.rmtree(self.directory, ignore_errors=True)
        os.makedirs(self.directory)
        return self.directory

    def start(self, built, started_at):
        """Make the build at `built` the second database and open the log."""
        live_schema_store.make_live(built, migration_rules.LIVE_APPLICATION_ID)
        os.replace(built, self.db_path)
        self._append({"started_at": started_at})

    def prepare(self, built):
        """A comparison build gets what the second database has, so the two can be compared."""
        live_schema_store.make_live(built, migration_rules.LIVE_APPLICATION_ID)

    def differences(self, built):
        """What the second database and `built` do not agree on."""
        return compare_store.differences(self.db_path, built)

    def remove(self):
        """End the period: the second database and its log go."""
        shutil.rmtree(self.directory, ignore_errors=True)


class SecondBuilds:
    """`side_by_side_port.Builds`: `build` is the build use case, `is_live()` answers for the configured database and
    `refresh()` merges the input files into the second one."""

    def __init__(self, build, files, is_live, refresh, emit=lambda line: None):
        self._build, self._files, self._is_live, self._refresh, self._emit = build, files, is_live, refresh, emit

    def primary_is_live(self):
        """Whether the configured database is already the source of truth."""
        return self._is_live()

    def fresh(self, directory):
        """A build of the files in a new file."""
        directory = self._files.system_temp_dir() if directory is None else directory
        self._files.makedirs(directory)
        path, _steps = self._build.build_to_temp(directory, self._emit)
        return path

    def refresh(self):
        """Merge the input files into the second database."""
        self._refresh()

    def discard(self, path):
        """Remove a build and its sidecars."""
        build_rules.remove_db_files(self._files.remove_if_exists, path)
