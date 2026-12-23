"""Port for what a new fact needs from the local file system, whichever storage keeps it."""

__arbor__ = {"ring": "domain_services"}

from typing import Optional, Protocol


class FactsFile(Protocol):
    """Where a facts file lives, and the fingerprint of the file a fact was extracted from."""

    def data_dir_of(self, data_path) -> str: ...
    def file_sha256(self, path) -> Optional[str]: ...
