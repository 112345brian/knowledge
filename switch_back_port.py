"""Domain service (tach layer `domain_services`): the port of the way back from the database to the files."""

__arbor__ = {"ring": "domain_services"}

from typing import ContextManager, Dict, List, Mapping, Optional, Protocol, Tuple


class SwitchBackError(Exception):
    """The way back cannot be taken; the database is still the source of truth. The message says why."""


class SwitchBackStore(Protocol):
    """The live database, the data directory and builds from it, for one switch back."""
    def locked(self) -> ContextManager:
        """Hold off every write to either storage."""

    def interrupted(self) -> bool:
        """Whether an earlier run replaced the database and stopped before removing its marker."""

    def finish(self) -> None:
        """Remove that marker."""

    def require_live(self) -> None:
        """SwitchBackError unless the database is the source of truth and the data directory is committed."""

    def draft(self) -> str:
        """A copy of the data directory to write into; returns its path."""

    def write_changes(self, draft: str) -> Dict[str, int]:
        """Write into the copy what the database holds and its files do not; returns how much of each."""

    def build(self, draft: str) -> str:
        """A build from the copy, in a temporary file."""

    def differences(self, built: str) -> List[Tuple[str, List[str], List[str]]]:
        """(what, keys only in the database, keys only in the build)."""

    def exposed(self, built: str) -> List[str]:
        """Source keys of facts private in the database that the build would show, or does not hold under that key."""

    def commit_files(self, draft: str, record: Mapping[str, object]) -> str:
        """Put the copy's changed files into the data directory, drop its marker and commit; returns the commit."""

    def keep_previous(self, stamp: str) -> str:
        """A copy of the live database that pruning never touches."""

    def replace_database(self) -> Optional[str]:
        """Put a build of the committed files where the database is, remove the last marker and rebuild the normal
        database. Returns what still needs doing, or None."""

    def discard(self, draft: str, built: Optional[str]) -> None:
        """Remove the copy and the trial build."""
