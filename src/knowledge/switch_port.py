"""Domain service (tach layer `domain_services`): the port of the switch that makes a database the source of truth."""

__arbor__ = {"ring": "domain_services"}

from dataclasses import dataclass
from typing import ContextManager, Dict, Mapping, Optional, Protocol, Tuple


class SwitchError(Exception):
    """The database cannot be switched; nothing was changed. The message says why."""


@dataclass(frozen=True)
class SwitchState:
    """Whether the configured database already carries the mark, and which marker files outside it exist."""
    marked: bool
    present: Tuple[str, ...]           # markers of a switch that got as far as writing them
    absent: Tuple[str, ...]            # missing, or left pending by a switch that stopped


class SwitchStore(Protocol):
    """The configured database, the data directory and a fresh build, for one switch."""
    def locked(self) -> ContextManager:
        """Hold off every rebuild, refresh and write to the files."""

    def state(self) -> SwitchState:
        """The marks as they are now."""

    def comparing(self) -> bool:
        """Whether a side-by-side period is running."""

    def committed_data(self) -> str:
        """The commit the data directory is at; SwitchError unless it is in git with nothing uncommitted."""

    def build(self, dry_run: bool) -> str:
        """A fresh build of the files in a new temporary file; returns its path. A dry run builds outside the
        database directory."""

    def prepare(self, path: str) -> Dict[str, int]:
        """Give the build its live tables and triggers and the mark, check it, and return row counts."""

    def verify_normal(self, path: str) -> None:
        """Build a throwaway normal database from it, leak check included."""

    def keep_previous(self, stamp: str) -> Optional[str]:
        """A copy of the current database that pruning never touches; None when there is none."""

    def mark_pending(self, record: Mapping[str, object]) -> None:
        """Before the database is replaced, say beside it that a switch is under way: from then until the markers are
        written, anything but the marked database is an error."""

    def clear_pending(self) -> None:
        """Take that back: the database was not replaced."""

    def publish(self, path: str) -> None:
        """Put the prepared build in place of the database, in one step."""

    def keep_first(self, stamp: str) -> Optional[str]:
        """A copy of the newly switched database, so it can be restored before anything else snapshots it; None if
        it could not be made."""

    def write_markers(self, record: Mapping[str, object]) -> Optional[str]:
        """Write the marker files and commit the one in the data directory; what failed, or None."""

    def build_normal(self) -> Optional[str]:
        """Rebuild knowledge-normal.db from the database, removing it on failure; what failed, or None."""

    def discard(self, path: str) -> None:
        """Remove a temporary build."""
