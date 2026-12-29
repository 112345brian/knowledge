"""When the background rebuild runs. Domain-services ring (tach layer `domain_services`): no clock, no files.

A change to the data starts `know autobuild`, which waits until the data has been quiet for a while and
then rebuilds once, so a run of adds costs one rebuild rather than one each. These are the pure decisions; the
times are plain numbers of seconds on one clock (file modification times and the wall clock).
"""

__arbor__ = {"ring": "domain_services"}

from dataclasses import dataclass
from typing import Mapping, Optional, Sequence

DEFAULT_QUIET_SECONDS = 90.0          # how long the data must go unchanged before a rebuild starts
LAUNCH_AGENT_LABEL = "local.knowledge.autobuild"
UNIT_NAME = "knowledge-autobuild"     # the systemd units and the Windows scheduled task
WINDOWS_POLL_MINUTES = 2              # Task Scheduler cannot watch a folder, so Windows checks this often
TASK_COMMAND_LIMIT = 261              # the longest command `schtasks /TR` accepts


@dataclass(frozen=True)
class AutobuildJob:
    """What an installed background rebuild runs: this interpreter, watching these paths, with this environment."""
    python: str
    watch_paths: Sequence[str]
    environment: Mapping[str, str]

    def program(self, *options: str) -> list:
        """The argv of one `know autobuild`."""
        return [self.python, "-P", "-m", "knowledge", "autobuild", *options]   # -P: not the current folder


def needs_rebuild(newest_change: Optional[float], last_attempt: Optional[float]) -> bool:
    """For a poll: whether the data changed since the last rebuild was started (or none ever was)."""
    return last_attempt is None or changed_since(newest_change, last_attempt)


def _systemd_text(value: str) -> str:
    """A value in a unit file, with systemd's `%` specifiers taken literally. A line break would start a new setting."""
    if "\n" in value or "\r" in value:
        raise ValueError(f"a systemd unit cannot hold a line break: {value!r}")
    return value.replace("%", "%%")


def _quoted(value: str) -> str:
    return '"' + _systemd_text(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def systemd_units(program: Sequence[str], watch_paths: Sequence[str], log_path: str, environment: Mapping[str, str]) -> dict:
    """{file name: text} of the systemd user units: the path unit watches `watch_paths` (not their subfolders) and starts
    the service, which runs `program` once; systemd starts no second copy while it runs."""
    command = " ".join(_quoted(a).replace("$", "$$") for a in program)
    variables = "".join(f"Environment={_quoted(f'{k}={v}')}\n" for k, v in environment.items())
    service = ("[Unit]\nDescription=Rebuild the knowledge database\n\n[Service]\nType=oneshot\nNice=10\n"
               f"IOSchedulingClass=idle\n{variables}ExecStart={command}\n"
               f"StandardOutput=append:{_systemd_text(log_path)}\nStandardError=append:{_systemd_text(log_path)}\n")
    watches = "".join(f"PathChanged={_systemd_text(p)}\nPathModified={_systemd_text(p)}\n" for p in watch_paths)
    watch = ("[Unit]\nDescription=Rebuild the knowledge database when its data changes\n\n[Path]\n"
             f"{watches}\n"
             "[Install]\nWantedBy=default.target\n")
    return {f"{UNIT_NAME}.service": service, f"{UNIT_NAME}.path": watch}


def windows_launcher(program: Sequence[str], log_path: str, environment: Mapping[str, str]) -> str:
    """The script `pythonw` runs from Task Scheduler: it sets the environment (a task carries none), runs `program`
    without a console window and appends its output to `log_path`."""
    return ("# Written by `know autobuild --install`; running that again overwrites it.\n"
            "import os\nimport subprocess\nimport sys\n\n"
            f"with open({log_path!r}, 'a', encoding='utf-8') as log:\n"
            f"    sys.exit(subprocess.call({list(program)!r}, env={{**os.environ, **{dict(environment)!r}}}, "
            "stdin=subprocess.DEVNULL,\n"
            "                             stdout=log, stderr=log, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)))\n")


def seconds_until_quiet(newest_change: Optional[float], now: float, quiet_seconds: float) -> float:
    """How long to wait before the data has been unchanged for `quiet_seconds` (0: it already has)."""
    if newest_change is None:
        return 0.0
    return max(0.0, newest_change + quiet_seconds - now)


def changed_since(newest_change: Optional[float], since: float) -> bool:
    """Whether the data changed at or after `since` (a change in the same instant counts: rebuild once more)."""
    return newest_change is not None and newest_change >= since


def launch_agent(label: str, program: Sequence[str], watch_paths: Sequence[str], log_path: str,
                 environment: Optional[Mapping[str, str]] = None) -> dict:
    """The launchd job that starts `program` whenever something under `watch_paths` changes. launchd starts at most
    one copy at a time; the program itself waits for quiet and batches the changes."""
    return {
        "Label": label,
        "ProgramArguments": list(program),
        "WatchPaths": list(watch_paths),
        "RunAtLoad": False,
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "Nice": 10,
        "StandardOutPath": log_path,
        "StandardErrorPath": log_path,
        "EnvironmentVariables": dict(environment or {}),
    }
