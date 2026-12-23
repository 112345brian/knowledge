"""Composition root for where facts are kept. A database marked as the source of truth is bound here to
database_revision_service and the SQLite adapters; otherwise the facts are the files.
Composition root (tach layer `composition`). The only place the bare database adapter is constructed (a test checks)."""

__arbor__ = {"ring": "composition"}

from knowledge.curation import database_revision_service
from knowledge.app import fact_ingest
from knowledge.build import fact_ingest_decisions
from knowledge.entities import entity_repository_store
from knowledge.facts import fact_repository_store
from knowledge.build import local_buildfiles
from knowledge.build import local_inputs
from knowledge.app import live_storage
from knowledge.build import local_stores
from knowledge.cutover import side_by_side_service
from knowledge.cutover import side_by_side_store
from knowledge.base import locks
from knowledge.app import wiring
from types import SimpleNamespace
from knowledge.curation.database_revision_service import DatabaseRevisionDeps
from knowledge.app.normal_outputs import NormalOutputs
from knowledge.base.locations import FACTS_FILENAME


class _Stores:
    """The build's SQLite stores, except that committing is the repository's to do, and the private entities the
    privacy rules apply are the database's."""

    def __init__(self, rules):
        self.load_privacy_rules = rules.load_rules

    def __getattr__(self, name):
        return getattr(local_stores, name)

    def unit_of_work(self, con):
        return SimpleNamespace(commit=lambda: None)


def _ingest(locations, rules):
    """`ingest(con, entry)` for the database adapter: one new entry inserted by the build's own fact ingest."""
    context = SimpleNamespace(stores=_Stores(rules), inputs=local_inputs, locations=locations)

    def ingest(con, entry):
        entries = fact_ingest_decisions.entry_refs([entry], FACTS_FILENAME)
        report = fact_ingest.compose(context, con).ingest_entries(con, entries, fact_ingest_decisions.GENERAL_FACTS)
        if report.unknown_citekeys:
            return f"--source-citekey {sorted(report.unknown_citekeys)[0]!r} not found in sources table"
        return None if report.ingested else "the entry is not one the database can hold"
    return ingest


def compose(locations, db_path=None, db_dir=None, files=local_buildfiles):
    """A `FactRepository` over the live database (`locations`' own unless `db_path` and `db_dir` name another)."""
    path, directory = db_path or locations.db_path, db_dir or locations.db_dir
    rules = live_storage.LiveRules(path)
    deps = wiring.verify(DatabaseRevisionDeps(
        repository=fact_repository_store.SqliteFactRepository(path, rules, locations.privacy_rules(),
                                                             _ingest(locations, rules)),
        entity_links=entity_repository_store.SqliteFactLinks(path),
        outputs=NormalOutputs(files, locations, rules_source=rules)))
    return database_revision_service.PublishedFactRepository(
        deps, path, directory, lambda: locks.file_lock(locks.lock_path(path)))


class ConfiguredFactRepositories:
    """`fact_repository_port.FactRepositories` for the configured database. Marked live, it holds the facts, whatever
    data directory or database a call names; otherwise the files of the named data directory do. Asked on each
    `open`, so a long-running server follows the mark."""

    def __init__(self, locations, git, files=local_buildfiles):
        self._locations, self._git, self._files = locations, git, files

    def open(self, data_dir, db=None, facts_file=None):
        """The repository that holds the facts for this call."""
        if live_storage.is_live(self._locations, self._files):
            return compose(self._locations, files=self._files)
        repository = fact_repository_store.FileFactRepository(
            data_dir, db, self._git, facts_file, lambda: live_storage.files_writer(self._locations, self._files))
        second = side_by_side_store.Shadow(self._locations)
        return side_by_side_service.MirroredRepository(
            repository, second,
            lambda: compose(second.locations, db_path=second.db_path, db_dir=second.directory, files=self._files))
