"""Changing the entities, subjects and privacy floor of the database that is the source of truth: the use case.
Application ring (tach layer `application`).

The edits are the same pure ones the files use (`entity_rules`, `subject_rules`). Each change is one transaction:
apply it, make the entity links match, raise what the privacy rules now cover, commit; then rebuild
knowledge-normal.db, removing it if that fails (the change stays saved). A merge takes a snapshot first.
"""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass, replace
from typing import Callable, ContextManager, List, Optional

from knowledge.entities import entity_link_rules
from knowledge.entities import entity_rules
from knowledge.privacy import privacy
from knowledge.database import snapshot_service
from knowledge.subjects import subject_rules
from knowledge.build.build_port import BuildOutputs
from knowledge.base.clock_port import Clock
from knowledge.curation.curation_port import CurationError, CurationSession, CurationStore
from knowledge.privacy.privacy_rules_port import Rules
from knowledge.database.snapshot_port import Snapshots
from knowledge.database.snapshot_service import SnapshotDeps


@dataclass(frozen=True)
class CurationDeps:
    """The database, the privacy rules that apply to it, the normal database outputs and snapshots."""
    curation: CurationStore
    rules: Rules
    outputs: BuildOutputs
    snapshots: Snapshots
    clock: Clock


@dataclass(frozen=True)
class CurationTarget:
    """The live database, where its normal database goes, its privacy rules file and the rebuild lock."""
    db_path: str
    db_dir: str
    rules_path: str
    lock: Callable[[], ContextManager]


@dataclass
class CurationResult:
    """What a change did, with the fields the edit commands report. `commit_error` says the change IS saved but
    the normal database could not be brought up to date."""
    ok: bool
    changed: bool = False
    what: Optional[str] = None
    path: Optional[str] = None
    message: Optional[str] = None
    errors: tuple = ()
    notes: tuple = ()
    dry_run: bool = False
    commit: Optional[str] = None
    commit_error: Optional[str] = None
    detached: bool = False
    stored_in: str = "database"

    def to_json(self):
        """The same keys the file edits report, and where the change was stored."""
        return {"ok": self.ok, "changed": self.changed, "what": self.what, "dry_run": self.dry_run, "path": self.path,
                "commit": self.commit, "commit_error": self.commit_error, "errors": list(self.errors),
                "notes": list(self.notes), "stored_in": self.stored_in}


def _publish(deps: CurationDeps, target: CurationTarget) -> Optional[str]:
    try:
        deps.outputs.build_normal(target.db_path, target.db_dir)
    except BaseException as e:
        deps.outputs.discard_normal(target.db_dir)
        if not isinstance(e, Exception):
            raise
        return f"the change IS saved in {target.db_path} but knowledge-normal.db was removed, not rebuilt: {e}"
    return None


def _floor(deps: CurationDeps, target: CurationTarget, session: CurationSession) -> tuple:
    """Links and the privacy floor for the entities the session now holds. Returns notes."""
    entities = [e.to_dict() for e in session.entities()]
    for fact in session.fact_texts():
        session.replace_links(fact.fact_id, entity_link_rules.mentioned(fact.texts, entities))
    rules = replace(deps.rules.load_rules(target.rules_path), entities=entity_rules.private_terms(entities))
    raised = session.apply_privacy(rules)
    return (f"raised to private: {raised} fact(s)",) if raised else ()


def _change(deps: CurationDeps, target: CurationTarget, what: str, dry_run: bool,
            apply: Callable[[CurationSession], tuple]) -> CurationResult:
    """`apply(session) -> (changed, notes)`, then the floor, the commit and the normal database."""
    with target.lock():
        try:
            with deps.curation.session() as session:
                changed, notes = apply(session)
                if not changed:
                    return CurationResult(True, what=what, path=target.db_path,
                                          notes=(f"no change: {target.db_path} already has this",))
                notes += _floor(deps, target, session)
                if dry_run:
                    return CurationResult(True, True, what, target.db_path, notes=notes, dry_run=True)
                session.unit_of_work.commit()
        except (CurationError, entity_rules.EntitiesError, subject_rules.SubjectsError,
                privacy.PrivacyRulesError) as e:
            return CurationResult(False, path=target.db_path, errors=(str(e),))
        return CurationResult(True, True, what, target.db_path, notes=notes, commit_error=_publish(deps, target))


def edit_entities(deps: CurationDeps, target: CurationTarget, edit, what: str, dry_run: bool = False) -> CurationResult:
    """`edit(entities as dicts) -> (new, changed)`, an `entity_rules` edit, on the stored entities."""
    def apply(session):
        new, changed = edit([e.to_dict() for e in session.entities()])
        if changed:
            session.replace_entities([entity_rules.Entity.from_dict(e) for e in new])
        return changed, ()
    return _change(deps, target, what, dry_run, apply)


def edit_subjects(deps: CurationDeps, target: CurationTarget, edit, what: str, dry_run: bool = False) -> CurationResult:
    """`edit(entries) -> (new, changed)`, a `subject_rules` edit, on the stored subjects; only what it changed is
    written."""
    def apply(session):
        stored = {e["name"]: e for e in session.subject_entries()}
        views = subject_rules.editable(list(stored.values()))
        new, changed = edit([dict(v, aliases=list(v["aliases"])) for v in views])
        if changed:
            before = {v["name"]: v for v in views}
            for entry in new:
                name = entry["name"]
                if before.get(name) != entry:
                    session.write_subject(subject_rules.edited(stored[name], before.get(name), entry))
        return changed, ()
    return _change(deps, target, what, dry_run, apply)


def rename_subject(deps: CurationDeps, target: CurationTarget, edit, old: str, new: str, what: str,
                   dry_run: bool = False) -> CurationResult:
    """`edit` is the `subject_rules` rename, run for its refusals; the stored subject keeps its row, so its facts,
    children and aliases stay with it."""
    def apply(session):
        views = subject_rules.editable(session.subject_entries())
        _, changed = edit(views)
        if changed:
            session.rename_subject(old, new)
        return changed, ()
    return _change(deps, target, what, dry_run, apply)


def reapply_privacy(deps: CurationDeps, target: CurationTarget) -> CurationResult:
    """Raise what the current rules cover. When the database will not take it, knowledge-normal.db is removed: it
    may hold what the rules now keep out of it."""
    result = _change(deps, target, "apply the privacy rules", False, lambda session: (True, ()))
    if not result.ok:
        deps.outputs.discard_normal(target.db_dir)
    return result


def merge_subjects(deps: CurationDeps, target: CurationTarget, old: str, into: str,
                   dry_run: bool = False) -> CurationResult:
    """Make subject `old` part of `into`: its facts, measurements, children and aliases move, and its name becomes
    an alias. Refused when that would make anything less private."""
    what = f"merge subject {old} into {into}"

    def apply(session):
        parents = session.subject_parents()
        problem = subject_rules.merge_problem(old, into, parents, session.deprecated_subjects())
        if problem:
            raise CurationError(problem)
        into_parent = subject_rules.parent_after_merge(old, into, parents)
        rules = deps.rules.load_rules(target.rules_path)
        after = {name: into if parent == old else parent for name, parent in parents.items() if name != old}
        after[into] = into_parent
        exposed = subject_rules.newly_exposed(
            parents, after, {old: into},
            lambda name, tree: privacy.subject_is_private(name, rules.with_context(parents=tree)))
        if exposed is not None:
            name = into if exposed == old else exposed
            raise CurationError(f"{exposed!r} is private and would not be afterwards; tag {name!r} private first "
                                "(`privacy tag`)")
        notes: List[str] = []
        if old in rules.subject_tags:
            notes.append(f"privacy_rules.json still tags {old!r}, which is now only an alias of {into!r}")
        if not dry_run:
            snapshot = snapshot_service.take_snapshot(SnapshotDeps(deps.snapshots, deps.clock), prune=False)
            notes.append(f"snapshot: {snapshot.path}")
        moved = session.merge_subjects(old, into, into_parent)
        notes.append(f"moved {moved} fact(s)")
        return True, tuple(notes)

    return _change(deps, target, what, dry_run, apply)
