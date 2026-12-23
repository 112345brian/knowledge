"""What one save of a fact may write, whichever storage holds it: the request's shape, the next revision
(`revisions.plan_next`) and the privacy floor. Storage adapters load a `Snapshot` under their lock, call `plan`, and
store what it returns; they decide nothing themselves. Domain services (tach layer `domain_services`)."""

__arbor__ = {"ring": "domain_services"}

from dataclasses import dataclass
from typing import List, Mapping, Optional, Tuple

from knowledge.privacy import privacy
from knowledge.facts import revisions


@dataclass(frozen=True)
class Snapshot:
    """Every fact as the storage holds it at the moment of a save."""
    states: Mapping[str, Mapping[str, object]]        # {source_key: latest revision}
    subjects: Mapping[str, Optional[str]]             # {source_key: canonical subject name}
    stored_text: Mapping[str, Mapping[str, object]]   # {source_key: free-text fields no revision carries}
    parents: Mapping[str, Optional[str]]              # {subject name: parent name}


def check(changes, reason, via, session_id=None, expect=None) -> Tuple[object, List[str]]:
    """(changes as they will be saved, problems with the request): what can be refused before anything is read."""
    changes, bad = revisions.normalize_changes(changes)
    return changes, [bad] if bad else revisions.check_request(changes, reason, via, session_id, expect)


def plan(source_key, changes, reason, via, session_id, expect, snapshot: Snapshot, rules: privacy.Rules,
         now_iso) -> revisions.RevisionResult:
    """The revision to store, or the reasons nothing may be. The privacy rules only raise: a fact they catch is
    saved private whatever was asked, and a request that would change nothing but that is refused."""
    changes, errors = check(changes, reason, via, session_id, expect)
    if errors:
        return revisions.RevisionResult(False, errors)
    result = revisions.plan_next(source_key, changes, reason, via, session_id, expect, snapshot.states, now_iso)
    if not result.ok or result.revision["visibility"] == "private":
        return result
    revision = result.revision
    known = set(snapshot.parents) | {s for s in snapshot.subjects.values() if s}
    floor = privacy.resolve_visibility(
        snapshot.subjects.get(source_key), revision["statement"], revision["visibility"],
        rules.with_context(parents=snapshot.parents, known_subjects=known),
        extra_text=privacy.free_text({**snapshot.stored_text.get(source_key, {}), **revision}))
    if floor.visibility != "private":
        return result
    revision = {**revision, "visibility": "private"}
    current = snapshot.states[source_key]
    if all(revision[f] == current[f] for f in revisions.MUTABLE_FIELDS):
        return revisions.RevisionResult(False, ["the privacy rules keep it private: " + floor.explain()])
    return revisions.RevisionResult(True, revision=revision)
