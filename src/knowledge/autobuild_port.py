"""The port the background rebuild reaches the world through (tach layer `domain_services`): the data's change times, the clock, sleeping and the
slot only one waiting autobuild may hold. `autobuild_store` implements it."""

__arbor__ = {"ring": "domain_services"}

from typing import ContextManager, Optional, Protocol


class AutobuildWorld(Protocol):
    """What the background rebuild needs from the world; `autobuild_store.LocalAutobuildWorld` is the real one."""

    def newest_change(self) -> Optional[float]:
        """The latest modification time of the watched data (seconds), or None when there is none to read."""

    def now(self) -> float:
        """The current time on the same clock as `newest_change`."""

    def sleep(self, seconds: float) -> None:
        """Wait `seconds`."""

    def waiting_slot(self) -> ContextManager[bool]:
        """Hold the one waiting slot: yields True if this process holds it, False if another one does."""


class Builder(Protocol):
    """Runs one rebuild of the live database; the script-backed build (`scripts`) is the real one."""

    def build(self) -> int:
        """Rebuild once and return the exit code (0: built and published)."""
