"""What follows a build, composed: the table report and knowledge-normal.db, built and leak-tested. Composition root:
the one place normal_db_service is bound to its SQLite adapters, shared by every path that writes a database."""

__arbor__ = {"ring": "composition"}

from knowledge.build import build_rules
from knowledge.normaltier import leak_scan_store
from knowledge.normaltier import normal_db_service
from knowledge.normaltier import normal_db_store
from knowledge.entities import privacy_store
from knowledge.app import wiring
from knowledge.build.build_port import NormalBuild
from knowledge.normaltier.normal_db_service import NormalDbDeps
from knowledge.normaltier.normal_rules import NORMAL_DB_NAME, format_counts


def deps_for(files):
    """The normal-db service's dependencies for these `files` (a BuildFiles) and the SQLite adapters, verified."""
    return wiring.verify(NormalDbDeps(files=files, source=normal_db_store, sink=normal_db_store, leak_scan=leak_scan_store))


class NormalOutputs:
    """What follows a build, over the normal-db builder: `build_port.BuildOutputs`. Privacy rules come from the
    private data dir unless given (a bad rules file raises: fail closed)."""

    def __init__(self, files, locations, rules=None, clients=None, rules_source=privacy_store):
        self._files, self._locations, self._rules, self._clients = files, locations, rules, clients
        self._source = rules_source          # what loads the rules file when no rules are given

    def report(self, path):
        con = self._files.open_database(path)
        try:
            existing = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
            lines = [f"  {table}: {con.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]}"
                     for table in self._report_tables(existing)]
        finally:
            con.close()
        return lines + [f"  file size: {self._files.size(path) / 1_000_000:.1f} MB"]

    def _report_tables(self, existing):
        """The core report tables, then the registered client sources' (`client_bootstrap`)."""
        from knowledge.app import client_bootstrap
        clients = self._clients or client_bootstrap.registry(self._files)
        return clients.report_tables(existing, build_rules.CORE_REPORT_TABLES)

    def build_normal(self, full_path, directory):
        rules = self._rules if self._rules is not None else self._source.load_rules(self._locations.privacy_rules())
        path, counts = normal_db_service.build_normal_atomic(deps_for(self._files), full_path, directory, rules, True)
        return NormalBuild(path, format_counts(counts))

    def discard_normal(self, directory):
        build_rules.remove_db_files(self._files.remove_if_exists, self._files.join(directory, NORMAL_DB_NAME))
