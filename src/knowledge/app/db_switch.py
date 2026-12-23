"""Composition root (tach layer `composition`) of `know db switch`: binds `switch_service` to the files,
the build and the normal database outputs."""

__arbor__ = {"ring": "composition"}

from knowledge.app import live_storage
from knowledge.build import local_buildfiles
from knowledge.base import private_git
from knowledge.cutover import side_by_side_store
from knowledge.cutover import switch_service
from knowledge.cutover import switch_store
from knowledge.cutover.switch_service import SwitchDeps
from knowledge.app.wiring import bind_all

API = ("switch_database",)


def compose(locations, clock, build_app, outputs, emit=lambda line: None, files=local_buildfiles):
    """The switch for these `locations`; `build_app` builds the fresh database and `outputs` its normal one."""
    store = switch_store.SwitchFiles(locations, build_app, outputs, files,
                                     live_storage.switch_lock_path(locations), private_git, emit,
                                     side_by_side_store.Shadow(locations).active)
    return bind_all(switch_service, SwitchDeps(store, clock), API)
