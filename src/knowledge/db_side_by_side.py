"""Composition root (tach layer `composition`) of the side-by-side commands: binds `side_by_side_service` to the
second database, the build and the refresh."""

__arbor__ = {"ring": "composition"}

from knowledge import client_bootstrap
from knowledge import live_storage
from knowledge import local_buildfiles
from knowledge import refresh
from knowledge import side_by_side_service
from knowledge import side_by_side_store
from knowledge.side_by_side_service import SideBySideDeps
from knowledge.wiring import bind_all

API = ("start", "compare", "stop")


def compose(locations, clock, build_app, emit=lambda line: None, files=local_buildfiles):
    """The commands for these `locations`; `build_app` builds from their files."""
    second = side_by_side_store.Shadow(locations)

    def refresh_second():
        refresh.compose(second.locations, clock, build_app, client_bootstrap.registry(), emit).refresh_database()
    builds = side_by_side_store.SecondBuilds(build_app, files, lambda: live_storage.is_live(locations),
                                             refresh_second, emit)
    return bind_all(side_by_side_service, SideBySideDeps(second, builds, clock), API)
