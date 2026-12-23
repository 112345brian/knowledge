"""Composition root (tach layer `composition`) of `knowledge.py db switch-back`: binds `switch_back_service` to the
files, the builds and the normal database outputs."""

__arbor__ = {"ring": "composition"}

import live_storage
import local_buildfiles
import private_git
import switch_back_service
import switch_back_store
from switch_back_service import SwitchBackDeps
from wiring import bind_all

API = ("switch_back",)


def compose(locations, clock, build_for, outputs, emit=lambda line: None, files=local_buildfiles):
    """The way back for these `locations`; `build_for(locations)` is the build use case."""
    store = switch_back_store.SwitchBackFiles(locations, build_for, outputs, files,
                                              live_storage.switch_lock_path(locations), private_git, emit)
    return bind_all(switch_back_service, SwitchBackDeps(store, clock), API)
