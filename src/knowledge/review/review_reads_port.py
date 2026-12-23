"""Read port for the pending review queue: the built database."""

__arbor__ = {"ring": "domain_services"}

from typing import Dict, List, Optional, Protocol


class ReviewReads(Protocol):
    def db_exists(self, db_path) -> bool: ...
    def list_pending(self, db) -> List[dict]: ...
    def subject_parents(self, db) -> Dict[str, Optional[str]]: ...
