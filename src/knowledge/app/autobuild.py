"""Composition root for the background rebuild (tach layer `composition`): binds `autobuild_service` to the data folder and the real rebuild,
and installs the launch agent that starts it when the data changes."""

__arbor__ = {"ring": "composition"}

import os
import sys

from knowledge.autobuild import autobuild_service
from knowledge.autobuild import autobuild_store
from knowledge.base import locks
from knowledge.base import script_runner
from knowledge.autobuild.autobuild_rules import LAUNCH_AGENT_LABEL, launch_agent
from knowledge.autobuild.autobuild_service import AutobuildDeps
from knowledge.base.script_runner_port import ScriptSettings
from knowledge.app.wiring import bind_all

API = ("run",)
LOG_PATH = os.path.expanduser("~/Library/Logs/knowledge-autobuild.log")


class ScriptBuild:
    """`autobuild_port.Builder` over the script-backed commands: one live rebuild (which takes the rebuild lock)."""

    def __init__(self, scripts):
        self._scripts = scripts

    def build(self) -> int:
        """Rebuild the live database once; the build script's exit code."""
        return self._scripts.build()


def compose(locations, scripts):
    """The autobuild for `locations`, rebuilding through `scripts` (the script-backed commands)."""
    slot = locks.lock_path(os.path.join(locations.db_dir, "autobuild-waiting"))
    world = autobuild_store.LocalAutobuildWorld(locations.private_data_dir, slot)
    return bind_all(autobuild_service, AutobuildDeps(world, ScriptBuild(scripts)), API)


def plist_path():
    """Where the launch agent's job file goes: this user's LaunchAgents folder."""
    return os.path.expanduser(f"~/Library/LaunchAgents/{LAUNCH_AGENT_LABEL}.plist")


def install(locations):
    """Install (or refresh) the launch agent that runs `know autobuild` when the data folder changes.
    Returns (plist path, launchctl's exit code)."""
    if locations.config_file is None:
        raise ValueError("these locations were not read from a config file, so the agent could not find them again")
    job = launch_agent(LAUNCH_AGENT_LABEL, [sys.executable, "-m", "knowledge", "autobuild"], [locations.private_data_dir],
                       LOG_PATH, script_runner.child_environment(ScriptSettings(locations.config_file), base={}))
    path = plist_path()
    return path, autobuild_store.install_launch_agent(job, path)
