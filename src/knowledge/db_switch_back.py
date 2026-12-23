"""Composition root (tach layer `composition`) of `know db switch-back`: binds `switch_back_service` to the
files, the builds and the normal database outputs."""

__arbor__ = {"ring": "composition"}

from knowledge import live_storage
from knowledge import local_buildfiles
from knowledge import private_git
from knowledge import switch_back_service
from knowledge import switch_back_store
from knowledge.switch_back_service import SwitchBackDeps
from knowledge.wiring import bind_all

API = ("switch_back",)


def compose(locations, clock, build_for, outputs, emit=lambda line: None, files=local_buildfiles):
    """The way back for these `locations`; `build_for(locations)` is the build use case."""
    store = switch_back_store.SwitchBackFiles(locations, build_for, outputs, files,
                                              live_storage.switch_lock_path(locations), private_git, emit)
    return bind_all(switch_back_service, SwitchBackDeps(store, clock), API)
