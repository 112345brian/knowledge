"""The side-by-side period (docs/db-source-of-truth.md, increment 4). Application ring (tach layer `application`).

The files stay the truth. Each write they take is repeated on a second database through the same adapters that would
serve it after a switch, and `compare` sets that database against a fresh build of the files.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, List, Optional, Tuple

from knowledge.build.build_rules import BuildError
from knowledge.base.clock_port import Clock
from knowledge.facts.fact_repository_port import Begun, FactRepository
from knowledge.cutover.side_by_side_port import Builds, SecondDatabase, SideBySideError

WANTED_DAYS, WANTED_WRITES = 14, 50             # the period the design suggests before switching


@dataclass(frozen=True)
class SideBySideDeps:
    """What the period's commands reach the world through."""
    second: SecondDatabase
    builds: Builds
    clock: Clock


@dataclass
class SideBySideResult:
    """`refused` means nothing was done. `ready` means long enough, enough writes, none failed and no difference."""
    refused: Optional[str] = None
    started_at: Optional[str] = None
    days: int = 0
    writes: int = 0
    failures: List[str] = field(default_factory=list)
    differences: List[Tuple[str, List[str], List[str]]] = field(default_factory=list)

    @property
    def ready(self):
        """Whether the comparison says a switch is safe."""
        return (self.refused is None and self.days >= WANTED_DAYS and self.writes >= WANTED_WRITES
                and not self.failures and not self.differences)


def _start(deps, result):
    if deps.builds.primary_is_live():
        raise SideBySideError("the database is already the source of truth; there is nothing to compare")
    if deps.second.active():
        raise SideBySideError("a side-by-side period is already running (`db compare` reports on it)")
    built = deps.builds.fresh(deps.second.directory_for_build())
    result.started_at = deps.clock.now_iso()
    deps.second.start(built, result.started_at)


def start(deps):
    """Build the second database from the files and begin repeating writes."""
    result = SideBySideResult()
    try:
        with deps.second.writing():                 # no write falls between the build and the start
            _start(deps, result)
    except (SideBySideError, BuildError, OSError) as e:
        result.refused = str(e)
    return result


def _days(started_at, now):
    return (now - datetime.fromisoformat(started_at)).days


def _compare(deps, result):
    if not deps.second.active():
        raise SideBySideError("no side-by-side period is running (`db compare-start` begins one)")
    lines = deps.second.log()
    result.started_at = lines[0]["started_at"]
    result.days = _days(result.started_at, deps.clock.now())
    writes = [line for line in lines[1:] if "kind" in line]
    result.writes = len(writes)
    result.failures = [f"{w['kind']}: {w['error']}" for w in writes if w.get("error")]
    try:
        deps.builds.refresh()
    except Exception as e:
        result.failures.append(f"refresh of the second database: {e}")
    built = deps.builds.fresh(None)
    try:
        deps.second.prepare(built)
        result.differences = deps.second.differences(built)
    finally:
        deps.builds.discard(built)


def compare(deps):
    """How long the period has run, how many writes it has seen, and what differs from a fresh build."""
    result = SideBySideResult()
    try:
        with deps.second.writing():
            _compare(deps, result)
    except (SideBySideError, BuildError, OSError) as e:
        result.refused = str(e)
    return result


def stop(deps):
    """End the period and remove the second database."""
    result = SideBySideResult()
    with deps.second.writing():
        if deps.second.active():
            deps.second.remove()
        else:
            result.refused = "no side-by-side period is running"
    return result


class _FixedTime:
    """The time of the write being repeated, so both storages record the same one."""

    def __init__(self, at):
        self._at = at

    def now(self):
        return datetime.fromisoformat(self._at)

    def now_iso(self):
        return self._at


class MirroredRepository:
    """`fact_repository_port.FactRepository` over the files, repeating what they take on the second database.
    Everything but a write is the files' own answer."""

    def __init__(self, files: FactRepository, second: SecondDatabase, database: Callable[[], FactRepository]):
        self._files, self._second, self._database = files, second, database

    def __getattr__(self, name):
        return getattr(self._files, name)

    def begin(self, publish=True, allow_dirty=False):
        """The files' change, mirrored."""
        begun = self._files.begin(publish, allow_dirty)
        if not begun.ok or begun.change is None:
            return begun
        return Begun(True, _MirroredChange(begun.change, self._second, self._database), notes=begun.notes,
                     repo=begun.repo, stored_in=begun.stored_in)


class _MirroredChange:
    def __init__(self, change, second, database):
        self._change, self._second, self._database = change, second, database

    def append_records(self, records, reject=None):
        with self._second.writing():
            added = self._change.append_records(records, reject)
            left_out = {i for i, _ in added.rejected}
            kept = [r for i, r in enumerate(records) if i not in left_out]
            if added.ok and kept and self._second.active():
                self._second.replay("add", lambda: self._add(kept))
            return added

    def append_revision(self, source_key, changes, reason, via, session_id=None, expect=None, *, clock):
        with self._second.writing():
            result = self._change.append_revision(source_key, changes, reason, via, session_id, expect, clock=clock)
            if result.ok and self._second.active():
                at = _FixedTime(result.revision["changed_at"])
                self._second.replay("revise", lambda: self._revise(source_key, changes, reason, via, session_id, at))
            return result

    def publish(self, message):
        return self._change.publish(message)

    def _add(self, records):
        change = self._database().begin().change
        added = change.append_records(records)
        if not added.ok or added.rejected:
            return "; ".join(added.errors or [reason for _, reason in added.rejected])
        return change.publish("").problem

    def _revise(self, source_key, changes, reason, via, session_id, at):
        change = self._database().begin().change
        result = change.append_revision(source_key, changes, reason, via, session_id, clock=at)
        return "; ".join(result.errors) if not result.ok else change.publish("").problem
