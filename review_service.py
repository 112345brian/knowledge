"""Review of pending facts (#6): list the queue, approve or reject items. The use case: it applies the
rules in `review_rules` (domain) through the port protocols (`*_port`) (it imports no adapter). `review` is the
facade that binds these functions to the real adapters and keeps the public API.

New ad hoc facts are written with status 'pending' (new_fact.NewFact.status). Approving one
never edits its entry in the JSON data files; it appends a revision (#30) that carries the whole
fact with status 'active', so the history reads: revision 1 pending, revision 2 active. A rebuild
then shows the fact as active. Rejecting appends a 'retracted' revision the same way.

Library API (the Typer `review-pending` / `approve` commands and the inbox, #33, are thin callers):
    list_pending(db)                       -> [row dict, ...] oldest first (from the built db)
    approve(refs, reason=..., ...)         -> ReviewResult
    reject(refs, reason, ...)              -> ReviewResult

`refs` are fact ids (int, or a string of digits; needs `db`), source_keys, or "all" (every
pending fact). Decisions are made from the data files + revision log, the source of truth, not
from the db, so they are right even when the db has not been rebuilt since the last approval.

Batch semantics (decided, tested):
  * Items are independent. A refused or failing item is reported in its own ItemResult and does
    not stop the others; unknown refs are reported, not fatal.
  * Nothing is rolled back: the revision log is append-only, so earlier items of a batch stay
    written when a later one fails. The single commit covers every revision that was written.
  * Only a PENDING fact can be approved/rejected. Anything else (already active, retracted,
    superseded) is "skipped" with its current status, so approving twice changes nothing. The
    pending check is repeated under the revision log's lock (append_revision's `expect`), so a
    fact retracted by another process after we looked is skipped, never re-activated.
  * Git (#10): same semantics as add_fact. If the data dir is in a git repo and commit=True, a
    dirty tree is refused up front (nothing written) unless allow_dirty; after the writes ONE
    commit contains only the revision log file. Not in a repo: written, not committed, with a note.
    A batch with nothing to do neither checks the tree nor commits.
Library code never prints or exits.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass
from typing import Any, Dict

import privacy
import review_rules
from fact_state import FactState
import revisions
from review_rules import ItemResult, ReviewResult
from privacy_rules_port import Rules
from private_git_port import PrivateGit
from review_reads_port import ReviewReads
from fact_repository_port import FactRepositories
from clock_port import Clock
from locations import Locations


@dataclass(frozen=True)
class ReviewDeps:
    """Everything this service reaches the world through; the composition root supplies each one."""
    git: PrivateGit
    fact_repositories: FactRepositories
    rules: Rules
    reads: ReviewReads
    clock: Clock
    locations: Locations

def list_pending(deps, db):
    """Pending facts of a built db, oldest first (see review_store.list_pending)."""
    return deps.reads.list_pending(db)


def current_states(deps, data_dir=None):
    """{source_key: current mutable snapshot incl. revision}; raises revisions.RevisionError."""
    return deps.reads.current_states(deps.locations.data_dir if data_dir is None else data_dir)


def default_data_dir(deps):
    """The private data directory the revision log lives in (what `data_dir=None` means)."""
    return deps.locations.data_dir


# --------------------------------------------------------------------------- display (the inbox page)

def rules_with_db_context(deps, data_dir, db):
    """The privacy rules of `data_dir` plus the subject tree from the db (read-only), as
    `privacy check` does. A missing or odd db only means less context, never a crash.
    Raises privacy.PrivacyRulesError when the rules file is unusable."""
    rules = deps.rules.load_rules(deps.locations.privacy_rules(data_dir))
    if db is None:
        return rules
    try:
        parents = deps.reads.subject_parents(db)
    except Exception:  # noqa: BLE001
        return rules
    return rules.with_context(parents=parents, known_subjects=set(parents))


def pending_view(deps, db_path, data_dir):
    """Everything a review page shows: {facts, hidden_reviewed, missing_from_snapshot, error}.
    Pending rows come from the built db; each is overlaid with the current state from the data
    files and revision log, and dropped when that says it is no longer pending. Never raises."""
    vm: Dict[str, Any] = {"facts": [], "hidden_reviewed": 0, "missing_from_snapshot": 0, "error": None}
    if not deps.reads.db_exists(db_path):
        vm["error"] = f"{db_path} does not exist: run `knowledge.py build` first"
        return vm
    try:
        rows = list_pending(deps, db_path)
        states = current_states(deps, data_dir)
        rules = rules_with_db_context(deps, data_dir, db_path)
    except (revisions.RevisionError, privacy.PrivacyRulesError) as e:
        vm["error"] = str(e)
        return vm
    except Exception as e:  # noqa: BLE001 - e.g. sqlite3.Error on a half-built db: show it, don't crash
        vm["error"] = f"could not read the database: {e}"
        return vm
    listed = set()
    for r in rows:
        key = r["source_key"]
        listed.add(key)
        cur = states.get(key)
        if cur is not None and not FactState.of(cur).is_pending:
            vm["hidden_reviewed"] += 1
            continue
        vm["facts"].append(review_rules.overlay_pending(r, cur, rules))
    vm["missing_from_snapshot"] = sum(1 for k, s in states.items() if FactState.of(s).is_pending and k not in listed)
    return vm


# --------------------------------------------------------------------------- resolve

def resolve_ref(deps, ref, states, db):
    """-> (source_key | None, problem | None). A fact id needs `db` (a connection or a path);
    a source_key resolves from `states` alone. May raise a db error when the db is unreadable."""
    kind, value = review_rules.parse_ref(ref)
    if kind == "bad":
        return None, value
    if kind == "id":
        if db is None:
            return None, "fact ids need a database to resolve; pass the source_key instead"
        found, key = deps.reads.source_key_for_id(db, value)
        return review_rules.key_from_id_row(value, found, key, states)
    return review_rules.key_in_states(value, states)


# --------------------------------------------------------------------------- transitions

def _transition(deps, refs, to_status, outcome, reason, via, session_id, data_dir, commit, allow_dirty, db, verb):
    result = ReviewResult()
    if isinstance(refs, (str, int)):
        refs = [refs]
    refs = list(refs)
    if not isinstance(reason, str) or not reason.strip():
        result.errors.append("reason is required")
        return result
    data_dir = deps.locations.data_dir if data_dir is None else data_dir
    log_path = deps.locations.revisions_log(data_dir)
    try:
        states = current_states(deps, data_dir)
    except revisions.RevisionError as e:
        result.errors.append(str(e))
        return result
    order = list(states)

    positioned = []

    def add(pos, item):
        positioned.append((pos, item))
        result.items = [i for _, i in sorted(positioned, key=lambda t: t[0])]  # input order, stable

    # Plan: one ItemResult per ref (or per pending fact for "all"), nothing written yet.
    plan, seen = [], set()
    for pos, ref in enumerate(refs):
        if isinstance(ref, str) and ref.strip().lower() == "all":
            todo = review_rules.pending_keys(states, order)
            for key in todo:
                if key not in seen:
                    seen.add(key)
                    plan.append((key, key, pos))
            if not todo:
                result.notes.append("no pending facts")
            continue
        key, problem = resolve_ref(deps, ref, states, db)
        if problem:
            add(pos, ItemResult(str(ref), "error" if "database" in problem else "unknown", None, problem))
            continue
        if key in seen:
            add(pos, ItemResult(str(ref), "skipped", key, "listed more than once in this batch"))
            continue
        seen.add(key)
        plan.append((str(ref), key, pos))
    todo = []
    for ref, key, pos in plan:
        state = FactState.of(states[key])
        status = state.status
        if not state.is_pending:
            add(pos, ItemResult(ref, "skipped", key, f"status is {status!r}, not pending"))
        else:
            todo.append((ref, key, pos))
    if not todo:
        return result

    repo = None
    if commit:
        try:
            repo = deps.git.find_repo(data_dir)
            if repo is None:
                result.notes.append(f"{data_dir} is not inside a git repository; the change will not be committed.")
            elif not allow_dirty:
                deps.git.ensure_clean_tree(repo)
        except deps.git.PrivateGitError as e:
            result.errors.append(str(e))
            return result

    facts = deps.fact_repositories.in_data_dir(data_dir)
    for ref, key, pos in todo:
        res = facts.append_revision(key, {"status": to_status}, reason, via, session_id,
                                    expect={"status": "pending"}, clock=deps.clock)
        if res.ok:
            add(pos, ItemResult(ref, outcome, key, revision=res.revision))
        elif any(e.startswith("precondition failed") for e in res.errors):
            # Changed by someone else since we looked (or a concurrent identical call won).
            add(pos, ItemResult(ref, "skipped", key, "no longer pending: " + "; ".join(res.errors)))
        else:
            add(pos, ItemResult(ref, "error", key, "; ".join(res.errors)))

    if repo is not None and result.changed:
        message = f"{verb}: {len(result.changed)} fact(s) ({', '.join(i.source_key for i in result.changed[:5])}" \
                  f"{', ...' if len(result.changed) > 5 else ''})"
        try:
            result.commit = deps.git.commit_private_change([log_path], message, repo)
            result.detached = deps.git.is_detached(repo)
        except deps.git.PrivateGitError as e:
            result.commit_error = f"the revisions ARE in {log_path} but are NOT committed: {e}"
    return result


def approve(deps, refs, reason="approved", via="cli", session_id=None, data_dir=None, commit=True,
            allow_dirty=False, db=None):
    """Approve pending facts: append a status='active' revision for each. See the module docstring."""
    return _transition(deps, refs, "active", "approved", reason, via, session_id, data_dir, commit, allow_dirty, db, "approve")


def reject(deps, refs, reason, via="cli", session_id=None, data_dir=None, commit=True, allow_dirty=False, db=None):
    """Reject pending facts: append a status='retracted' revision for each. `reason` is required.
    Only pending facts are rejected; retracting an active fact is a different operation."""
    return _transition(deps, refs, "retracted", "rejected", reason, via, session_id, data_dir, commit, allow_dirty, db, "reject")
