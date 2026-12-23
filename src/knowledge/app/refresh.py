"""Composition root of the refresh: binds refresh_service to the SQLite adapters, the ordinary build (for the scratch
database) and the normal-database outputs, and holds the rebuild lock while it runs."""

__arbor__ = {"ring": "composition"}

from knowledge.build import build_rules
from knowledge.build import local_buildfiles
from knowledge.base import locks
from knowledge.app import live_storage
from knowledge.cutover import refresh_rules
from knowledge.cutover import refresh_service
from knowledge.app import wiring
from knowledge.app.normal_outputs import NormalOutputs
from knowledge.cutover.refresh_service import RefreshDeps
from knowledge.cutover.refresh_store import SqliteRefreshStore
from knowledge.database.snapshot_store import SqliteSnapshots


class BuildScratch:
    """`refresh_port.ScratchBuild` over the build use case: the same importers as a rebuild, into a temp file."""

    def __init__(self, build_app, files, emit):
        self._build, self._files, self._emit = build_app, files, emit

    def build(self):
        path, _steps = self._build.build_to_temp(self._files.system_temp_dir(), self._emit)
        return path

    def discard(self, path):
        build_rules.remove_db_files(self._files.remove_if_exists, path)


class Refresh:
    def __init__(self, deps, locations, clients):
        self._deps, self._locations, self._clients = deps, locations, clients

    def refresh_database(self, allow_large_delete=False):
        live_storage.is_live(self._locations)      # a missing or damaged source of truth says so before anything runs
        sources = self._clients.check(self._locations.client_sources)
        with locks.file_lock(locks.lock_path(self._locations.db_path)):
            return refresh_service.refresh(
                self._deps, refresh_rules.CORE_SPECS + self._clients.refresh_specs(sources),
                self._clients.refresh_derivations(sources), allow_large_delete,
                directory=self._locations.db_dir, db_path=self._locations.db_path,
                rules_path=self._locations.privacy_rules())


def compose(locations, clock, build_app, clients, emit=lambda line: None, files=local_buildfiles):
    deps = wiring.verify(RefreshDeps(
        refresh_store=SqliteRefreshStore(locations.db_path),
        scratch=BuildScratch(build_app, files, emit),
        snapshots=SqliteSnapshots(locations.db_path, files.join(locations.db_dir, "snapshots")),
        clock=clock,
        outputs=NormalOutputs(files, locations, clients=clients, rules_source=live_storage.LiveRules(locations.db_path)),
        rules=live_storage.LiveRules(locations.db_path)))
    return Refresh(deps, locations, clients)
