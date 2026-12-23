"""Subject command use cases. File and database work is supplied through ports."""

__arbor__ = {"ring": "application"}

from dataclasses import dataclass
from knowledge.privacy import privacy
from knowledge.subjects import subject_rules
from knowledge.privacy.privacy_rules_port import Rules
from knowledge.base.entity_queries_port import EntityQueries
from knowledge.base.private_git_port import PrivateGit
from knowledge.subjects.subject_files_port import SubjectFiles, SubjectMerge
from knowledge.base.locations import Locations


@dataclass(frozen=True)
class SubjectsDeps:
    """Everything this service reaches the world through; the composition root supplies each one."""
    git: PrivateGit
    subject_files: SubjectFiles
    subject_merge: SubjectMerge
    entity_queries: EntityQueries
    rules: Rules
    locations: Locations


def known_subjects(deps: SubjectsDeps):
    assert deps.entity_queries is not None
    return deps.entity_queries.known_subjects(deps.locations.db_path)


def rows(deps: SubjectsDeps, db=None):
    assert deps.entity_queries is not None
    return deps.entity_queries.subject_rows(deps.locations.db_path if db is None else db)


def detail(deps: SubjectsDeps, name):
    assert deps.entity_queries is not None
    rows = deps.entity_queries.subject_rows(deps.locations.db_path)
    by_name = {row["name"]: row for row in rows}
    via_alias = False
    if name not in by_name:
        owner = next((row for row in rows if name in row["aliases"]), None)
        if owner is None:
            return None
        name, via_alias = owner["name"], True
    result = dict(by_name[name], children=[row["name"] for row in rows if row["parent"] == name])
    result["resolved_from_alias"] = via_alias
    return result


def alias(deps: SubjectsDeps, name, value, known, allow_dirty=False, dry_run=False):
    assert deps.subject_files is not None
    assert deps.git is not None
    files = deps.subject_files
    return files.edit_file(
        lambda entries: subject_rules.add_alias(entries, name, value, known=set(known), domain=known.get(name)),
        f"add alias {value} to {name}", f"subjects: alias {value} -> {name}", allow_dirty, dry_run,
        path=deps.locations.subjects_file(), git=deps.git)


def describe(deps: SubjectsDeps, name, text, known, allow_dirty=False, dry_run=False):
    assert deps.subject_files is not None
    assert deps.git is not None
    files = deps.subject_files
    return files.edit_file(
        lambda entries: subject_rules.describe(entries, name, text, known=set(known), domain=known.get(name)),
        f"set description of {name}", f"subjects: describe {name}", allow_dirty, dry_run, path=deps.locations.subjects_file(), git=deps.git)


def deprecate(deps: SubjectsDeps, name, replaced_by, known, allow_dirty=False, dry_run=False):
    assert deps.subject_files is not None
    assert deps.git is not None
    files = deps.subject_files
    return files.edit_file(
        lambda entries: subject_rules.deprecate(entries, name, replaced_by, known=set(known), domain=known.get(name)),
        f"deprecate {name}" + (f" (use {replaced_by})" if replaced_by else ""),
        f"subjects: deprecate {name}", allow_dirty, dry_run, path=deps.locations.subjects_file(), git=deps.git)


def _refuse_exposure(deps: SubjectsDeps, entries, new, renames):
    """SubjectsError when the edit from `entries` to `new` would make a private subject stop being private: facts
    filed under it later would be stored as public; or when it would make the tree loop. The tags are the privacy
    rules'; the tree is the database's, with what the entries say on top. An entry showing no parent does not hide
    the database's (a parent these edits cannot name reads as none); only a parent the edit changed replaces it."""
    rules = deps.rules.load_rules(deps.locations.privacy_rules())
    before = dict(deps.entity_queries.subject_parents(deps.locations.db_path))
    before.update((e["name"], e["parent"]) for e in entries if e["parent"] is not None)

    def renamed(name):
        return None if name is None else renames.get(name, name)

    after = {renamed(n): renamed(p) for n, p in before.items()}
    was = {renamed(e["name"]): renamed(e["parent"]) for e in entries}
    changed = [e for e in new if e["parent"] != was.get(e["name"])]
    after.update((e["name"], e["parent"]) for e in changed)
    for e in changed:
        if privacy.subject_chain(e["name"], rules.with_context(parents=after))[1]:
            raise subject_rules.SubjectsError(f"parent cycle: {e['name']!r} would be its own ancestor")

    def private(name, parents):
        return privacy.subject_is_private(name, rules.with_context(parents=parents))

    exposed = subject_rules.newly_exposed(before, after, renames, private)
    if exposed is not None:
        name = renames.get(exposed, exposed)
        raise subject_rules.SubjectsError(f"{exposed!r} is private and would not be afterwards; tag {name!r} "
                                          "private first (`privacy tag`)")


def parent(deps: SubjectsDeps, name, value, relation, known, allow_dirty=False, dry_run=False):
    """Put `name` under `value`, or under nothing when `value` is None."""
    def edit(entries):
        stored = deps.entity_queries.subject_parents(deps.locations.db_path).get(name)
        if value is None and stored is not None and not subject_rules.SLUG_RE.match(stored):
            raise subject_rules.SubjectsError(f"{name!r} is under {stored!r}, a name these commands cannot clear; "
                                              "put it under another subject first")
        new, changed = subject_rules.set_parent(entries, name, value, relation, known=set(known), domain=known.get(name))
        if changed:
            _refuse_exposure(deps, entries, new, {})
        return new, changed

    what = f"clear the parent of {name}" if value is None else f"put {name} under {value}"
    return deps.subject_files.edit_file(
        edit, what, f"subjects: parent {name} -> {value or '(none)'}", allow_dirty, dry_run,
        path=deps.locations.subjects_file(), git=deps.git)


def rename(deps: SubjectsDeps, old, new_name, known, allow_dirty=False, dry_run=False):
    """Call subject `old` by `new_name`, keeping `old` as an alias."""
    def edit(entries):
        new, changed = subject_rules.rename(entries, old, new_name, known=set(known), domain=known.get(old))
        if changed:
            _refuse_exposure(deps, entries, new, {old: new_name})
        return new, changed

    return deps.subject_merge.rename(
        edit, old, new_name, f"rename {old} to {new_name}", f"subjects: rename {old} -> {new_name}", allow_dirty,
        dry_run, path=deps.locations.subjects_file(), git=deps.git)


def merge(deps: SubjectsDeps, old, into, dry_run=False):
    """Make subject `old` part of `into` (only where the database is the source of truth)."""
    return deps.subject_merge.merge(old, into, dry_run)
