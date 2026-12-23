"""Append one ad hoc fact: the use case. It applies the rules in `new_fact` (domain) through the ports in
`*_port` (the facts file, the privacy rules, the clock, fresh ids, the default paths) and imports no
adapter. `add_fact` is the facade that binds it to the real adapters, keeps the public API and is also the
`python3 add_fact.py` script.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass
from typing import Optional

from knowledge.base import locations
from knowledge.facts import new_fact
from knowledge.privacy import privacy
from knowledge.facts.new_fact import AddResult, DataFileError
from knowledge.base.clock_port import Clock
from knowledge.facts.fact_repository_port import FactChange, FactRepositories
from knowledge.intake.facts_file_port import FactsFile
from knowledge.base.ids_port import Ids
from knowledge.privacy.privacy_rules_port import Rules
from knowledge.base.locations import Locations


@dataclass(frozen=True)
class AddFactDeps:
    """Everything this service reaches the world through; the composition root supplies each one."""
    facts_file: FactsFile
    rules: Rules
    clock: Clock
    ids: Ids
    locations: Locations
    fact_repositories: FactRepositories


def _repository(deps, data_path=None, db_path=None):
    """The storage new facts go to: `data_path` is the facts file, and names the data directory."""
    data_path = deps.locations.data_path if data_path is None else data_path
    db_path = deps.locations.db_path if db_path is None else db_path
    return deps.fact_repositories.open(deps.facts_file.data_dir_of(data_path), db_path, data_path)


def validate_fact(deps, fact, db_path=None):
    """Returns (errors, notes). Never prints. Same rules and messages the CLI has always had."""
    errors, notes = new_fact.check_fact(fact), []
    if fact.source_citekey:
        error, note = _repository(deps, db_path=db_path).citekey_problem(fact.source_citekey)
        if error:
            errors.append(error)
        if note:
            notes.append(note)
    return errors, notes


def build_entry(deps, fact, visibility=None):
    """The JSON entry seed_general_facts.py expects (see new_fact.build_entry). `visibility` is the
    resolved value from privacy.resolve_visibility (append_fact passes it); left None it falls back
    to the caller's request."""
    origin = locations.canonical_path(fact.origin_path.strip()) if fact.origin_path and fact.origin_path.strip() else None
    return new_fact.build_entry(fact, visibility, deps.ids.new_source_key(), deps.clock.now_iso(),
                                origin_sha256=deps.facts_file.file_sha256(origin) if origin else None)


def resolve_privacy(deps, fact, data_path, db_path):
    """The privacy rules (privacy_rules.json next to the data file) applied to one fact. Subject
    context comes from the db when it has a subjects table (parents for tag inheritance, and the set
    of known subjects) plus subjects already in the facts file; with no usable db the unknown-subject
    rule is not enforced (nothing to compare against). Raises privacy.PrivacyRulesError."""
    rules = deps.rules.load_rules(deps.locations.privacy_rules(deps.facts_file.data_dir_of(data_path)))
    tree = _repository(deps, data_path, db_path).subject_tree()
    if tree.problem:
        raise DataFileError(tree.problem)
    return privacy.resolve_visibility(fact.subject, fact.statement, fact.visibility,
                                      rules.with_context(parents=tree.parents, known_subjects=tree.known),
                                      extra_text=privacy.free_text(vars(fact)))


def canonicalize_subject(deps, fact, data_path):
    """#43: file the fact under its canonical subject. An alias is rewritten in place (`fact.subject`) and
    reported in the returned notes; a deprecated subject is refused with the replacement named. With no
    subjects.json beside the data file nothing changes. Returns (notes, error_or_None); never raises."""
    canon, notes, error = _repository(deps, data_path).canonical_subject(fact.subject)
    if error is None:
        fact.subject = canon
    return notes, error


def append_fact(deps, fact, data_path=None, db_path=None, refuse_repeat=False, change: Optional[FactChange] = None):
    """Validate and append one fact. Returns an AddResult; never prints or exits. The stored
    visibility is the most restrictive of the request, the subject tag and the keyword list (#31).
    `refuse_repeat` refuses a fact whose subject and statement any recorded fact already has, checked under the write lock.
    It is off by default for migrate-memory, which tells facts apart by file key, not by statement.
    `change` is the caller's `FactChange`, which it then publishes; without one the fact is written unpublished."""
    data_path = deps.locations.data_path if data_path is None else data_path
    db_path = deps.locations.db_path if db_path is None else db_path
    errors, notes = validate_fact(deps, fact, db_path)
    if errors:
        return AddResult(ok=False, errors=errors, notes=notes)
    subject_notes, subject_error = canonicalize_subject(deps, fact, data_path)
    notes = notes + subject_notes
    if subject_error:
        return AddResult(ok=False, errors=[subject_error], notes=notes)
    try:
        resolution = resolve_privacy(deps, fact, data_path, db_path)
    except (privacy.PrivacyRulesError, DataFileError) as e:
        return AddResult(ok=False, errors=[str(e)], notes=notes)
    fact, waits = new_fact.settle_auto_approval(fact, resolution.visibility)
    notes = notes + ([waits] if waits else [])
    entry = build_entry(deps, fact, visibility=resolution.visibility)
    own = change is None
    if change is None:
        begun = _repository(deps, data_path, db_path).begin(publish=False)
        change = begun.change
        if change is None:
            return AddResult(ok=False, errors=begun.errors, notes=notes)
    added = change.append_records([entry], reject=new_fact.repeat_reason if refuse_repeat else None)
    if own:
        published = change.publish(f"add-fact: {fact.subject} ({fact.trust_level})")
        if published.problem:
            notes = notes + [f"the fact IS saved in {published.where} but is {published.problem}"]
    if not added.ok:
        return AddResult(ok=False, errors=added.errors, notes=notes)
    if added.rejected:
        return AddResult(ok=False, errors=[reason for _, reason in added.rejected], notes=notes)
    return AddResult(ok=True, notes=notes, entry=entry, total=added.total, privacy=resolution)


@dataclass
class RecordResult:
    """`append_fact` plus the git safety net (#10), for the caller to report. Nothing is printed here.
    `refused` is a git refusal (a dirty tree) before anything was written; `commit_error` means the fact IS
    in the file but not committed; `repo` is None when the data file is not inside a git repository."""
    added: Optional[AddResult] = None
    refused: Optional[str] = None
    repo: Optional[str] = None
    data_dir: str = ""
    message: str = ""
    commit: Optional[str] = None
    detached: bool = False
    commit_error: Optional[str] = None
    stored_in: Optional[str] = None     # the database written, when there is nothing to commit

    @property
    def ok(self):
        return self.refused is None and self.added is not None and self.added.ok


def record_fact(deps, fact, data_path=None, db_path=None, allow_dirty=False):
    """Append one fact and, when the data file lives in a git repo, commit only that file. The tree must be
    clean first (unless allow_dirty). A fact already recorded is refused (`added.ok` is False). A non-git data dir (a throwaway test layout) is written without
    committing. Returns a RecordResult; never prints or exits."""
    data_path = deps.locations.data_path if data_path is None else data_path
    out = RecordResult(data_dir=deps.facts_file.data_dir_of(data_path))
    begun = _repository(deps, data_path, db_path).begin(True, allow_dirty)
    if not begun.ok:
        out.refused = "; ".join(begun.errors)
        return out
    out.repo, out.stored_in = begun.repo, begun.stored_in
    out.added = append_fact(deps, fact, data_path=data_path, db_path=db_path, refuse_repeat=True, change=begun.change)
    if not out.added.ok:
        return out
    message = f"add-fact: {fact.subject} ({fact.trust_level})"
    published = begun.change.publish(message)
    if out.repo is not None:
        out.message = message
    out.commit, out.detached = published.commit, published.detached
    if published.problem:
        out.commit_error = published.detail
    return out
