"""Go back from the database to the files (docs/db-source-of-truth.md, "Rollback"). Application ring
(tach layer `application`).

What was written since the switch is put into a copy of the data directory and built. Only when that build holds what
the database holds are the files changed, committed, and the build put in the database's place.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from knowledge.build.build_rules import BuildError
from knowledge.base.clock_port import Clock
from knowledge.cutover.switch_back_port import SwitchBackError, SwitchBackStore


@dataclass(frozen=True)
class SwitchBackDeps:
    """What the way back reaches the world through."""
    back_store: SwitchBackStore
    clock: Clock


@dataclass
class SwitchBackResult:
    """`refused` means the database is still the source of truth and no file changed. `differences` are what a build
    of the rewritten files would get wrong."""
    dry_run: bool = False
    refused: Optional[str] = None
    done: bool = False
    written: Dict[str, int] = field(default_factory=dict)
    differences: List[Tuple[str, List[str], List[str]]] = field(default_factory=list)
    commit: Optional[str] = None
    previous: Optional[str] = None
    problems: List[str] = field(default_factory=list)


def _refuse_if_wrong(deps, built, result, accept_differences):
    store = deps.back_store
    exposed = store.exposed(built)
    if exposed:                             # never accepted: it would publish what was private
        raise SwitchBackError(f"the files would show or lose {len(exposed)} private fact(s): {', '.join(exposed[:5])}")
    result.differences = store.differences(built)
    if result.differences and not (accept_differences or result.dry_run):
        names = ", ".join(name for name, _, _ in result.differences)
        raise SwitchBackError(f"a build of the files would not hold what the database holds ({names}); nothing was "
                              "changed. `--dry-run` lists the rows, `--accept-differences` goes back without them")


def _replace(deps, result):
    problem = deps.back_store.replace_database()
    result.done = True
    if problem:
        result.problems.append(problem)


def _switch_back(deps, result, accept_differences):
    store = deps.back_store
    if store.interrupted():
        if not result.dry_run:
            store.finish()
            result.done = True
        return
    store.require_live()
    draft, built = store.draft(), None
    try:
        result.written = store.write_changes(draft)
        built = store.build(draft)
        _refuse_if_wrong(deps, built, result, accept_differences)
        if result.dry_run:
            return
        result.previous = store.keep_previous(deps.clock.now().strftime("%Y%m%d-%H%M%S"))
        result.commit = store.commit_files(draft, {"switched_back_at": deps.clock.now_iso()})
        _replace(deps, result)
    finally:
        store.discard(draft, built)


def switch_back(deps, dry_run=False, accept_differences=False):
    """Go back to the files, or with `dry_run` say what that would write and lose."""
    result = SwitchBackResult(dry_run=dry_run)
    try:
        with deps.back_store.locked():
            _switch_back(deps, result, accept_differences)
    except (SwitchBackError, BuildError, OSError) as e:
        if result.commit:
            result.problems.append(f"the files are written and committed; run `db switch-back` again: {e}")
        else:
            result.refused = str(e)
    return result
