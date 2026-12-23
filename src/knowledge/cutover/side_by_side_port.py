"""Domain service (tach layer `domain_services`): ports of the side-by-side period."""

__arbor__ = {"ring": "domain_services"}

from typing import Any, ContextManager, List, Mapping, Optional, Protocol, Sequence, Tuple


class SideBySideError(Exception):
    """The side-by-side command cannot run; nothing was changed. The message says why."""


class SecondDatabase(Protocol):
    """The second database and its log."""
    db_path: str

    def writing(self) -> ContextManager:
        """Held by one write, from the files to the second database."""

    def active(self) -> bool:
        """Whether the period is on."""

    def replay(self, kind: str, action) -> None:
        """Repeat one write here and log it; never raises."""

    def log(self) -> Sequence[Mapping[str, Any]]:
        """The log's lines, the first of which says when the period started."""

    def directory_for_build(self) -> str:
        """An empty directory for the second database."""

    def start(self, built: str, started_at: str) -> None:
        """Make this build the second database and begin the log."""

    def prepare(self, built: str) -> None:
        """Give a comparison build the live tables."""

    def differences(self, built: str) -> List[Tuple[str, List[str], List[str]]]:
        """(what, keys only in the second database, keys only in the build)."""

    def remove(self) -> None:
        """End the period."""


class Builds(Protocol):
    """The builds the period needs."""
    def primary_is_live(self) -> bool:
        """Whether the configured database is already the source of truth."""

    def fresh(self, directory: Optional[str]) -> str:
        """A build of the files in a new file in `directory` (None: a temporary one); returns its path."""

    def refresh(self) -> None:
        """Merge the input files into the second database, as `db refresh` would after a switch."""

    def discard(self, path: str) -> None:
        """Remove a build."""
