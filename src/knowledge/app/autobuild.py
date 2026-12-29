"""Composition root for the background rebuild (tach layer `composition`): binds `autobuild_service` to the data folder and the real rebuild,
and installs it with the operating system's scheduler."""

__arbor__ = {"ring": "composition"}

import os
import sys

from knowledge.autobuild import autobuild_service
from knowledge.autobuild import autobuild_store
from knowledge.base import locks
from knowledge.base import script_runner
from knowledge.autobuild.autobuild_rules import AutobuildJob
from knowledge.autobuild.autobuild_service import AutobuildDeps
from knowledge.base.script_runner_port import ScriptSettings
from knowledge.app.wiring import bind_all

API = ("run",)


class ScriptBuild:
    """`autobuild_port.Builder` over the script-backed commands: one live rebuild (which takes the rebuild lock)."""

    def __init__(self, scripts):
        self._scripts = scripts

    def build(self) -> int:
        """Rebuild the live database once; the build script's exit code."""
        return self._scripts.build()


def _input_files(locations):
    """The client inputs, which live outside the data folder: a change to one also makes the database out of date."""
    return tuple(sorted(set(locations.client_inputs.values())))


def compose(locations, scripts):
    """The autobuild for `locations`, rebuilding through `scripts` (the script-backed commands)."""
    stem = os.path.join(locations.db_dir, "autobuild")
    world = autobuild_store.LocalAutobuildWorld(locations.private_data_dir, locks.lock_path(stem + "-waiting"),
                                                locks.lock_path(stem + "-last-attempt"),
                                                _input_files(locations))
    return bind_all(autobuild_service, AutobuildDeps(world, ScriptBuild(scripts)), API)


def install(locations, scheduler=None):
    """Install (or refresh) the background rebuild with this system's scheduler. Returns (the file written, 0 or the
    exit code of the command that failed)."""
    if locations.config_file is None:
        raise ValueError("these locations were not read from a config file, so the job could not find them again")
    job = AutobuildJob(sys.executable, (locations.private_data_dir, *_input_files(locations)),
                       script_runner.child_environment(ScriptSettings(locations.config_file), base={}))
    return (scheduler or autobuild_store.system_scheduler()).install(job)
