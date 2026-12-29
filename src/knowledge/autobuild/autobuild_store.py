"""Adapter for the background rebuild (tach layer `infrastructure`): the watched data folder's change times, the wall clock, sleeping, the one
waiting slot (a non-blocking file lock), and installing the job that starts it: launchd on macOS, systemd user units on
Linux, a scheduled task on Windows."""

__arbor__ = {"ring": "infrastructure"}

import os
import plistlib
import subprocess
import sys
import time

from knowledge.autobuild import autobuild_rules as rules
from knowledge.base import locks


def _write(path, text):
    """Replace the file at `path` with `text` (UTF-8, LF line ends), creating its folder."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def run_command(argv):
    """Run a scheduler command and return its exit code; ValueError when the program is not installed."""
    try:
        return subprocess.run(argv, capture_output=True).returncode
    except FileNotFoundError as e:
        raise ValueError(f"{argv[0]} is not available here, so the background rebuild cannot be installed; run "
                         "`know autobuild --if-changed` from your own scheduler") from e


class LocalAutobuildWorld:
    """`autobuild_port.AutobuildWorld` over the data folder `watch_dir` and the input files
    outside it, `watch_files`; `slot_path` is the waiting slot's lock."""

    def __init__(self, watch_dir, slot_path, attempt_path, watch_files=()):
        self._watch_dir, self._slot_path, self._attempt_path = watch_dir, slot_path, attempt_path
        self._watch_files = tuple(watch_files)

    def last_attempt(self):
        """The start time `record_attempt` kept, or None when there is none that can be read."""
        try:
            with open(self._attempt_path, encoding="utf-8") as f:
                return float(f.read())
        except (OSError, ValueError):
            return None

    def record_attempt(self, started):
        """Keep `started` for the next process."""
        _write(self._attempt_path, repr(float(started)))

    def newest_change(self):
        """The latest modification time of the folder (an added or removed file changes it),
        its files and the watched files."""
        try:
            times = [os.stat(self._watch_dir).st_mtime]
            with os.scandir(self._watch_dir) as entries:
                for entry in entries:
                    try:
                        times.append(entry.stat().st_mtime)
                    except OSError:
                        continue          # removed while scanning: the folder's own time already moved
        except OSError:
            return None
        for path in self._watch_files:
            try:
                times.append(os.stat(path).st_mtime)
            except OSError:
                continue              # missing, or being replaced: the build reports a missing input itself
        return max(times)

    def now(self):
        """The wall clock: the same clock as the files' modification times."""
        return time.time()

    def sleep(self, seconds):
        """Wait `seconds`."""
        time.sleep(seconds)

    def waiting_slot(self):
        """The one waiting slot: a non-blocking lock that yields whether this process got it."""
        return locks.try_file_lock(self._slot_path)


class LaunchdScheduler:
    """`autobuild_port.AutobuildScheduler` for macOS: a launch agent that watches the data folder."""

    def __init__(self, home, run=run_command, uid=None):
        self._home, self._run, self._uid = home, run, uid

    def install(self, job):
        """Write the launch agent's plist and (re)load it for this user."""
        path = os.path.join(self._home, "Library", "LaunchAgents", f"{rules.LAUNCH_AGENT_LABEL}.plist")
        log_path = os.path.join(self._home, "Library", "Logs", "knowledge-autobuild.log")
        agent = rules.launch_agent(rules.LAUNCH_AGENT_LABEL, job.program(), job.watch_paths, log_path, job.environment)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            plistlib.dump(agent, f)
        os.replace(tmp, path)
        domain = f"gui/{os.getuid() if self._uid is None else self._uid}"
        self._run(["launchctl", "bootout", f"{domain}/{rules.LAUNCH_AGENT_LABEL}"])   # not loaded yet: fine
        return path, self._run(["launchctl", "bootstrap", domain, path])


class SystemdScheduler:
    """`autobuild_port.AutobuildScheduler` for Linux: a systemd user path unit that watches the data folder."""

    def __init__(self, config_home, state_home, run=run_command):
        self._config_home, self._state_home, self._run = config_home, state_home, run

    def install(self, job):
        """Write both units, then reload systemd and (re)start the watch."""
        folder = os.path.join(self._config_home, "systemd", "user")
        log_path = os.path.join(self._state_home, "knowledge", "autobuild.log")
        os.makedirs(os.path.dirname(log_path), exist_ok=True)     # systemd does not create it
        for name, text in rules.systemd_units(job.program(), job.watch_paths, log_path, job.environment).items():
            _write(os.path.join(folder, name), text)
        watch = f"{rules.UNIT_NAME}.path"
        code = 0
        for command in (["daemon-reload"], ["enable", watch], ["restart", watch]):
            code = self._run(["systemctl", "--user", *command])
            if code:
                break
        return os.path.join(folder, watch), code


class TaskScheduler:
    """`autobuild_port.AutobuildScheduler` for Windows: a scheduled task that checks for changes every few minutes."""

    def __init__(self, local_app_data, run=run_command):
        self._local_app_data, self._run = local_app_data, run

    def install(self, job):
        """Write the launcher script and create (or replace) the task that runs it with `pythonw`."""
        folder = os.path.join(self._local_app_data, "knowledge")
        launcher = os.path.join(folder, "autobuild.pyw")
        pythonw = os.path.join(os.path.dirname(job.python), "pythonw.exe")
        command = f'"{pythonw}" "{launcher}"'
        if len(command) > rules.TASK_COMMAND_LIMIT:
            raise ValueError(f"the task's command is longer than the {rules.TASK_COMMAND_LIMIT} characters Task "
                             f"Scheduler accepts: {command}")
        _write(launcher, rules.windows_launcher(job.program("--if-changed"), os.path.join(folder, "autobuild.log"),
                                                job.environment))
        return launcher, self._run(["schtasks", "/Create", "/F", "/TN", rules.UNIT_NAME, "/SC", "MINUTE", "/MO",
                                    str(rules.WINDOWS_POLL_MINUTES), "/TR", command])


def scheduler_for(platform, environ):
    """The installer for `platform` (a `sys.platform` value), with this user's folders taken from `environ`."""
    home = os.path.expanduser("~")
    if platform == "darwin":
        return LaunchdScheduler(home)
    if platform.startswith("linux"):
        return SystemdScheduler(environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"),
                                environ.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state"))
    if platform == "win32":
        return TaskScheduler(environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local"))
    raise ValueError(f"`autobuild --install` supports macOS, Linux with systemd and Windows, not {platform!r}; run "
                     "`know autobuild --if-changed` from your own scheduler")


def system_scheduler():
    """The installer for the system this runs on."""
    return scheduler_for(sys.platform, os.environ)
