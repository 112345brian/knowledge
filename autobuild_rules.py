"""When the background rebuild runs. Domain-services ring (tach layer `domain_services`): no clock, no files.

A change to the data starts `knowledge.py autobuild`, which waits until the data has been quiet for a while and
then rebuilds once, so a run of adds costs one rebuild rather than one each. These are the pure decisions; the
times are plain numbers of seconds on one clock (file modification times and the wall clock).
"""

__arbor__ = {"ring": "domain_services"}

from typing import Mapping, Optional, Sequence

DEFAULT_QUIET_SECONDS = 90.0          # how long the data must go unchanged before a rebuild starts
LAUNCH_AGENT_LABEL = "local.knowledge.autobuild"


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
