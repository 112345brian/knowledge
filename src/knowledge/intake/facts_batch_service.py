"""Batch add_facts (the use case, through the port protocols (`*_port`); `facts_batch` is the facade that binds it to the real adapters): the library behind `know add-facts`, the MCP `add_facts` tool (#2) and
the `register facts` review protocol (#32, docs/register-facts-protocol.md).

    result = facts_batch.add_facts([{"statement": "...", "subject": "coffee"}, ...])

One call = one validation pass, one lock, one atomic write of general_facts.json, one private_git
commit (#10). Reuses add_fact's validate_fact / build_entry / privacy resolver (#31) unchanged.

Decisions (each is tested):

  * Validation is ALL-OR-NOTHING. If any item is invalid (bad subject, unknown key, empty
    statement, a citekey the db does not have...) nothing is written; every item gets an outcome
    ('invalid' with its errors, or 'not_saved' for the valid ones) so the caller can fix the list
    and send it again whole.
  * Everything after validation is PER ITEM and never aborts the rest:
      - privacy: the requested visibility is only an INPUT; the stored value is the most
        restrictive of request, subject tag and keyword list (#31). A raise is not a refusal: the
        item is saved private and the result carries the rule that did it.
      - duplicates: an item whose (subject, statement) already exists in general_facts.json, or
        earlier in the same batch, is skipped with outcome 'duplicate' (so re-running a file
        writes nothing). Matching is exact apart from Unicode NFC, whitespace runs and case.
        It looks at every entry in the file, whatever its review status.
      - mode gate (only when a `session` is passed): a fact that resolves to private while the
        session is in normal mode is 'refused' (modes.WriteRefused text); the rest are saved.
        Mode off refuses the whole call.
  * Batch-level failures (not a list, over MAX_BATCH items, unreadable facts file, dirty
    knowledge-private tree, mode off) write nothing and set `result.errors`.
  * Facts reviewed in the chat are 'active' (a human reviewed them); pass status='pending' to queue
    them for review (#6).
  * Dates and statements are stored exactly as given (surrounding whitespace is trimmed by
    build_entry, nothing else). The tool never resolves 'next week' into a date.
  * Every item needs freshness (#7): `recheck_by`, or `no_decay: true` plus a non-blank
    `recheck_rationale` (neither, or both, makes the item invalid and, the batch being
    all-or-nothing, writes nothing). Freshness is derived; an item cannot supply it.
  * Caller-set source_key, status, captured_via, session_id and captured_at are not accepted per
    item: the batch assigns them. Unknown item keys are an error, never silently dropped.
  * Git (#10), same as add_fact: data dir inside a git repo -> clean tree required first (unless
    allow_dirty) and one commit of general_facts.json only; not in a repo -> written, with a note.
    A commit failure leaves the facts written and sets `commit_error` (CLI exit 3).
  * Visibility resolution sees the facts file as it was BEFORE the batch, so a new subject is
    private for every item of the batch that uses it (fail closed), not just the first.

Callers must read the result: tests/test_facts_batch.py scans the repo and fails on a discarded
`add_facts(...)` call.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass
from typing import List, Optional

from knowledge.intake import facts_batch_rules
from knowledge.privacy import modes
from knowledge.facts import new_fact
from knowledge.privacy import privacy
from knowledge.intake.facts_batch_rules import (BatchResult, DEFAULT_CAPTURED_VIA, DEFAULT_TRUST, ITEM_KEYS, ItemResult,  # noqa: F401  (re-exported by the facade)
                               MAX_BATCH)
from knowledge.facts.new_fact import DataFileError
from knowledge.facts.new_fact import NewFact
from knowledge.intake.add_fact_port import AddFact
from knowledge.facts.fact_repository_port import FactRepositories
from knowledge.intake.facts_file_port import FactsFile
from knowledge.base.locations import FACTS_FILENAME, Locations


@dataclass(frozen=True)
class FactsBatchDeps:
    """Everything this service reaches the world through; the composition root supplies each one."""
    fact_repositories: FactRepositories
    facts_file: FactsFile
    add_fact: AddFact
    locations: Locations

_norm = new_fact.norm
_parse_item = facts_batch_rules.parse_item


def _default_requested(session):
    """The resolver input when an item names no visibility (modes.prepare_write's convention)."""
    if session is not None and modes.get_mode(session) == "private":
        return "private"
    return "normal"


def add_facts(deps, items, status="active", captured_via=DEFAULT_CAPTURED_VIA, session_id=None, data_dir=None,
              dry_run=False, commit=True, allow_dirty=False, session=None, db_path=None):
    """Validate and append a batch of facts. Returns a BatchResult; never prints or exits.

    `items`: list of dicts with `statement` and `subject` required, plus freshness (#7: `recheck_by`, or
    `no_decay: true` with a `recheck_rationale`; neither or both is refused); optional trust_level (default
    'unverified'), notes, recheck_by, recheck_rationale, trust_rationale, source_quote,
    source_citekey, source_locator, domain, is_original_claim, is_personal, visibility (a request
    that can only raise privacy). `data_dir` defaults to PRIVATE_DATA_DIR. `session` (a modes
    Session) turns on the mode gate. `dry_run` validates and resolves but writes and commits nothing.
    """
    result = BatchResult(dry_run=bool(dry_run))
    data_path = deps.locations.data_path if data_dir is None else deps.locations.in_data_dir(FACTS_FILENAME, data_dir)
    db_path = deps.locations.db_path if db_path is None else db_path

    if not isinstance(items, list):
        result.errors.append(f"items must be a list, got {type(items).__name__}")
        return result
    if len(items) > MAX_BATCH:
        result.errors.append(f"{len(items)} items is over the limit of {MAX_BATCH} per call; split the list")
        return result
    if not items:
        result.notes.append("no items; nothing to do")
        return result
    if session is not None and modes.get_mode(session) == "off":
        result.errors.append(str(modes.ModeOff("writing")))
        return result

    requested_default = _default_requested(session)
    facts: List[Optional[NewFact]] = []  # parallel to items until the batch validation gate
    for index, raw in enumerate(items):
        fields, errors = _parse_item(raw)
        item = ItemResult(index=index, outcome="invalid")
        result.items.append(item)
        if fields is not None:
            item.statement = fields.get("statement") if isinstance(fields.get("statement"), str) else None
            item.subject = fields.get("subject") if isinstance(fields.get("subject"), str) else None
        fact = None
        if not errors:
            fact = facts_batch_rules.build_fact(fields, requested_default, captured_via, session_id, status)
            errors, notes = deps.add_fact.validate_fact(fact, db_path)
            if not errors:
                subject_notes, subject_error = deps.add_fact.canonicalize_subject(fact, data_path)
                notes = notes + subject_notes
                if subject_error:
                    errors = [subject_error]
                else:
                    item.subject = fact.subject
            result.notes.extend(n for n in notes if n not in result.notes)
        item.errors = errors
        facts.append(fact if not errors else None)

    if any(i.errors for i in result.items):
        for i in result.items:
            if not i.errors:
                i.outcome = "not_saved"
                i.errors = ["not saved: another item in this batch is invalid (the batch is all-or-nothing)"]
        return result

    valid_facts = [fact for fact in facts if fact is not None]
    assert len(valid_facts) == len(facts), "validated batch lost a fact"

    # Privacy: resolved for every item before anything is written.
    resolutions = []
    for item, fact in zip(result.items, valid_facts):
        try:
            resolution = deps.add_fact.resolve_privacy(fact, data_path, db_path)
        except (privacy.PrivacyRulesError, DataFileError) as e:
            result.errors.append(str(e))
            for i in result.items:
                i.outcome, i.errors = "not_saved", [] if i is not item else [str(e)]
            return result
        resolutions.append(resolution)
        item.requested = fact.visibility
        item.visibility = resolution.visibility
        item.raised = resolution.raised_above_request
        item.rule = resolution.explain()

    todo = []  # (item, fact, resolution) cleared by the mode gate
    for item, fact, resolution in zip(result.items, valid_facts, resolutions):
        if session is not None:
            try:
                stored = modes.check_write(session, resolution)
            except modes.WriteRefused as e:
                item.outcome, item.errors = "refused", [str(e)]
                continue
            assert stored == resolution.visibility
        todo.append((item, fact, resolution))
    if not todo:
        return result

    repository = deps.fact_repositories.open(deps.facts_file.data_dir_of(data_path), db_path, data_path)
    if dry_run:
        # Show what a real call would do, duplicates included (read-only look at the file).
        recorded = repository.recorded()
        if not recorded.ok:
            result.errors.extend(recorded.errors)
            for item, _, _ in todo:
                item.outcome, item.errors = "not_saved", []
            return result
        existing = facts_batch_rules.existing_keys(recorded.records)
        for item, fact, _ in todo:
            key = (fact.subject, _norm(fact.statement))
            if key in existing:
                item.outcome, item.errors = "duplicate", ["already present (same subject and statement)"]
            else:
                existing.add(key)
                item.outcome = "would_save"
        return result

    begun = repository.begin(commit, allow_dirty)
    if not begun.ok:
        result.errors.extend(begun.errors)
        for item, _, _ in todo:
            item.outcome, item.errors = "not_saved", []
        return result
    result.notes.extend(begun.notes)
    result.stored_in = begun.stored_in

    entries = [deps.add_fact.build_entry(fact, visibility=resolution.visibility) for _, fact, resolution in todo]

    added = begun.change.append_records(entries, reject=facts_batch_rules.duplicate_reason)
    if not added.ok:
        result.errors.extend(added.errors)
        for item, _, _ in todo:
            item.outcome, item.errors = "not_saved", []
        return result
    rejected = dict(added.rejected)
    for pos, ((item, _, _), entry) in enumerate(zip(todo, entries)):
        if pos in rejected:
            item.outcome, item.errors = "duplicate", [rejected[pos]]
        else:
            item.outcome, item.source_key = "saved", entry["source_key"]
    result.total = added.total

    saved = result.saved
    if saved:
        subjects = sorted({i.subject for i in saved})
        message = f"add-facts: {len(saved)} fact(s) ({', '.join(subjects[:3])}{', ...' if len(subjects) > 3 else ''})"
        published = begun.change.publish(message)
        result.commit, result.detached = published.commit, published.detached
        if published.problem:
            result.commit_error = f"the facts ARE in {published.where} but are {published.problem}"
    return result
