"""Make a fresh build the source of truth (docs/db-source-of-truth.md). Application ring (tach layer `application`).

Under one lock: the data files are committed, a new database is built from them (a database that was built earlier or
changed by hand is never reused), given its live tables and the mark, and checked; the old database is copied aside;
the new one replaces it; then the markers outside it are written. A dry run stops before anything is kept or replaced.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from knowledge.build.build_rules import BuildError
from knowledge.base.clock_port import Clock
from knowledge.cutover.switch_port import SwitchError, SwitchStore


@dataclass(frozen=True)
class SwitchDeps:
    """What the switch reaches the world through."""
    switch_store: SwitchStore
    clock: Clock


@dataclass
class SwitchResult:
    """`refused` means nothing was changed. `switched` means the database is the source of truth now; `problems`
    then lists what still needs doing."""
    dry_run: bool = False
    refused: Optional[str] = None
    switched: bool = False
    finished_earlier: bool = False      # it already carried the mark; only missing markers were (or would be) written
    counts: Dict[str, int] = field(default_factory=dict)
    data_commit: Optional[str] = None
    previous: Optional[str] = None
    first: Optional[str] = None
    problems: List[str] = field(default_factory=list)


def _record(deps, result):
    return {"switched_at": deps.clock.now_iso(), "data_commit": result.data_commit, "previous": result.previous}


def _finish_earlier(deps, state, result):
    result.finished_earlier = True
    try:                                # the files are not written any more, so HEAD is still what was built from
        result.data_commit = deps.switch_store.committed_data()
    except SwitchError:
        result.data_commit = None
    if not result.dry_run:
        problem = deps.switch_store.write_markers(_record(deps, result))
        result.problems += [problem] if problem else []
    return result


def _switch(deps, result):
    store = deps.switch_store
    state = store.state()
    if state.marked:
        if not state.absent:
            raise SwitchError("the database is already the source of truth")
        return _finish_earlier(deps, state, result)
    if store.comparing() and not result.dry_run:
        raise SwitchError("a side-by-side period is running; end it first (`know db compare-stop`)")
    if state.present:
        raise SwitchError(f"{state.present[0]} says the database was already switched, but it is missing, damaged or "
                          "not that database. If `db switch-back` was interrupted, run `know db switch-back` again; "
                          "otherwise restore the database from a snapshot instead of switching again")
    result.data_commit = store.committed_data()
    fresh = store.build(result.dry_run)
    try:
        result.counts = store.prepare(fresh)
        store.verify_normal(fresh)
        if store.committed_data() != result.data_commit:
            raise SwitchError("the data directory changed while the database was being built")
        if result.dry_run:
            return result
        stamp = deps.clock.now().strftime("%Y%m%d-%H%M%S")
        result.previous = store.keep_previous(stamp)
        store.mark_pending(_record(deps, result))
        try:
            store.publish(fresh)
        except BaseException:
            store.clear_pending()       # the old database is still in place
            raise
        result.switched = True          # from here the database is the truth, whatever else fails
    finally:
        store.discard(fresh)
    result.first = store.keep_first(stamp)
    if result.first is None:
        result.problems.append("no copy of the new database was made: run `know db snapshot` now")
    for problem in (store.write_markers(_record(deps, result)), store.build_normal()):
        if problem:
            result.problems.append(problem)
    return result


def switch_database(deps, dry_run=False):
    """Switch, or with `dry_run` report what a switch would do and keep nothing. Never prints or exits."""
    result = SwitchResult(dry_run=dry_run)
    try:
        with deps.switch_store.locked():
            return _switch(deps, result)
    except (SwitchError, BuildError, OSError) as e:
        if result.switched:
            result.problems.append(str(e))
        else:
            result.refused = str(e)
    return result
