"""Adapter for the background rebuild (tach layer `infrastructure`): the watched data folder's change times, the wall clock, sleeping, the one
waiting slot (a non-blocking file lock), and installing the macOS launch agent that starts it."""

__arbor__ = {"ring": "infrastructure"}

import os
import plistlib
import subprocess
import time

from knowledge.base import locks


class LocalAutobuildWorld:
    """`autobuild_port.AutobuildWorld` over the data folder `watch_dir`; `slot_path` is the waiting slot's lock."""

    def __init__(self, watch_dir, slot_path):
        self._watch_dir, self._slot_path = watch_dir, slot_path

    def newest_change(self):
        """The latest modification time of the folder (an added or removed file changes it) and its files."""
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


def install_launch_agent(job, plist_path):
    """Write the launchd job `job` (a plist dict) to `plist_path` and (re)load it for this user. Returns launchctl's
    exit code for the load (0: loaded)."""
    os.makedirs(os.path.dirname(plist_path), exist_ok=True)
    tmp = plist_path + ".tmp"
    with open(tmp, "wb") as f:
        plistlib.dump(job, f)
    os.replace(tmp, plist_path)
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{job['Label']}"], capture_output=True)   # not loaded yet: fine
    return subprocess.run(["launchctl", "bootstrap", domain, plist_path], capture_output=True).returncode
