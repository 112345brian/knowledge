"""The background rebuild, an application service (tach layer `application`): wait until the data has been quiet, rebuild once, and go again if it changed
during the rebuild.

Only one autobuild waits at a time. One that finds the slot taken exits at once: the holder rebuilds after it,
because it rebuilds again whenever the data changed after its last rebuild started. The holder checks once more
after letting the slot go, so a change that arrived while it was finishing (and found the slot taken) is never
dropped. A failed rebuild is reported, not retried: the next change starts another try.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass
from knowledge.autobuild.autobuild_port import AutobuildWorld, Builder
from knowledge.autobuild.autobuild_rules import changed_since, needs_rebuild, seconds_until_quiet


@dataclass(frozen=True)
class AutobuildDeps:
    """Everything the background rebuild reaches the world through; the composition root supplies each one."""
    world: AutobuildWorld
    builder: Builder


def run(deps, quiet_seconds, emit=lambda line: None, only_if_changed=False):
    """Wait for quiet, rebuild, repeat while the data keeps changing. Returns the last rebuild's exit code (0 when
    another autobuild is already waiting and this one did nothing). With `only_if_changed` (a scheduler that polls
    instead of watching), do nothing unless the data changed since the last rebuild started."""
    world = deps.world
    if only_if_changed and not needs_rebuild(world.newest_change(), world.last_attempt()):
        return 0
    code = 0
    while True:
        last_started = None
        with world.waiting_slot() as held:
            if not held:
                emit("another autobuild is already waiting; it will include this change")
                return code
            while True:
                wait = seconds_until_quiet(world.newest_change(), world.now(), quiet_seconds)
                if wait > 0:
                    emit(f"waiting {wait:.0f}s for the data to go quiet")
                    world.sleep(wait)
                    continue
                last_started = world.now()
                world.record_attempt(last_started)
                emit("rebuilding")
                code = deps.builder.build()
                emit(f"rebuild finished with exit code {code}")
                if code != 0 or not changed_since(world.newest_change(), last_started):
                    break
                emit("the data changed during the rebuild; going again")
        if code != 0 or not changed_since(world.newest_change(), last_started):
            return code
        emit("the data changed while finishing; going again")
