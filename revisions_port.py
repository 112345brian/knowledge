"""Port for the persisted entries the revision log applies to.

Reading the log into the build database is `build_repositories_port.RevisionRepository` (`read_log`, `insert`,
`write_back`, ...), and appending a revision is `fact_repository_port.FactRepository`; this port is only the entry
files the CLI services read.
"""

__arbor__ = {"ring": "domain_services"}

from typing import List, Protocol


class Revisions(Protocol):
    def load_entries(self, data_dir) -> List[dict]: ...
