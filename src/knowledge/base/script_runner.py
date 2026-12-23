"""Starts the build and the client tools as child processes: the adapter behind `script_runner_port`.

Infrastructure ring (tach layer `infrastructure`): it implements the `ScriptRunner` port with `subprocess`, and is the
only place the CLI starts a Python subprocess, so the Typer app itself imports no `subprocess`. It alone knows that a
child's `ScriptSettings` travel as the KNOWLEDGE_CONFIG and KNOWLEDGE_FROZEN_NOW environment variables."""

__arbor__ = {"ring": "infrastructure"}

import os
import subprocess
import sys

# The two variables that choose a child's config file and clock; this adapter owns how a child is told. The
# first is the one paths.py reads (tests/test_paths.py pins that the two spellings agree). The parent's own values
# are never inherited.
CONFIG_ENV_VAR = "KNOWLEDGE_CONFIG"
FROZEN_NOW_ENV_VAR = "KNOWLEDGE_FROZEN_NOW"


def child_environment(settings=None, base=None):
    """The environment a child is started with: `base` (default: this process's) without the two configuration
    variables, plus those `settings` (a `ScriptSettings`) asks for."""
    base = os.environ if base is None else base
    env = {k: v for k, v in base.items() if k not in (CONFIG_ENV_VAR, FROZEN_NOW_ENV_VAR)}
    if settings is not None:
        env[CONFIG_ENV_VAR] = settings.config_file
        if settings.frozen_now is not None:
            env[FROZEN_NOW_ENV_VAR] = settings.frozen_now
    return env


def run_module(module, args=(), settings=None):
    """Run `python -m module` with this interpreter, where the package is installed, configured with `settings`, and
    return its exit code. `-P` keeps the current folder off the import path, so a stray `knowledge.py` there is not
    what runs."""
    return subprocess.call([sys.executable, "-P", "-m", module, *args], env=child_environment(settings))
