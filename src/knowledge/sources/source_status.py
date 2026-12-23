"""Source status over time, editions and source-to-source relations (#41). Library only;
`source_status_store` runs the audit's SQL and `know audit-source-status` wraps it. Domain: no db, no file.

Why: the premise audit (#1) follows claim -> fact, but nothing followed fact -> source. A retracted paper or a
replaced textbook edition should flag the facts built on it. Archival practice treats a record's reliability as
something that can change; Crossref's Crossmark names the editorial update types, of which we keep the ones
that change what a reader should do.

On `sources`:
  status                  active | corrected | expression-of-concern | retracted | superseded  (default active)
  status_date             when that status began, YYYY / YYYY-MM / YYYY-MM-DD, or NULL (never invented)
  status_note             free text, e.g. the notice URL (private: left out of the normal-only DB)
  edition                 free text ("2nd edition")
  original_published_date the work's first publication, because published_date is the edition's date
Table `source_relations(source_id, relation, related_source_id)`: "source_id <relation> related_source_id":
  replaces        the first source replaces the second (the second is superseded, whatever its own status says)
  is-version-of   the first is a version (preprint, translation, reprint) of the second
Both relations are directed, may not relate a source to itself, and may not form a cycle.

Where the data lives: sources are loaded from vault note frontmatter (step 02) and manual_sources.json
(step 01), so status is a plain field read from there, with `status_date`, and git is its history. There is
NO revision log for sources: that would be a second place to keep the same fact. What would change this:
status changes that need a reason, an author, or retroactive "what did we believe on date X" answers for
sources (then sources need the append-only treatment facts got in #30).

The audit lists active/pending facts that cite a source whose status is retracted, expression-of-concern, or
superseded WITH a replacement (a `replaces` relation points at it; chains are followed to the newest
source). Sources marked superseded with no replacement are reported separately, not as rows.
"""

__arbor__ = {"ring": "model"}

import enum
import re
from dataclasses import dataclass
from typing import NamedTuple, Optional

from knowledge.base import validtime


class SourceStatus(str, enum.Enum):
    """A source's reliability over time. A `str` enum, so a value read from JSON or the db compares equal to it."""
    ACTIVE = "active"
    CORRECTED = "corrected"
    EXPRESSION_OF_CONCERN = "expression-of-concern"
    RETRACTED = "retracted"
    SUPERSEDED = "superseded"

    @property
    def flags_dependents(self):
        """Whether facts built on a source in this status are listed by the premise audit (a superseded source
        only when something replaces it; see `REASONS`)."""
        return self in (SourceStatus.RETRACTED, SourceStatus.EXPRESSION_OF_CONCERN, SourceStatus.SUPERSEDED)


STATUS_VALUES = tuple(s.value for s in SourceStatus)  # keep in sync with schema.sql
RELATIONS = ("replaces", "is-version-of")  # keep in sync with schema.sql
DEFAULT_STATUS = SourceStatus.ACTIVE.value
REASONS = ("retracted", "expression-of-concern", "superseded")
_FIELDS = ("status", "status_date", "status_note", "edition", "original_published_date")


class SourceStatusError(Exception):
    """A source's status fields or relations are invalid. The message names the source."""


def _text(value, where, field):
    if value is None:
        return None
    if not isinstance(value, str):
        raise SourceStatusError(f"{where}: {field} must be text, not {type(value).__name__}")
    return value.strip() or None


@dataclass(frozen=True)
class SourceState:
    """A source's status fields as one validated value: its status, since when, why, which edition and when the
    work was first published. Built from the loosely typed frontmatter or JSON the sources come from."""
    status: SourceStatus = SourceStatus.ACTIVE
    status_date: Optional[str] = None
    status_note: Optional[str] = None
    edition: Optional[str] = None
    original_published_date: Optional[str] = None

    @classmethod
    def from_raw(cls, raw, where):
        """`raw` is a dict with any of the five keys missing or None. A source with none of them is `active` with a
        NULL status_date (legacy: no invented dates). Raises SourceStatusError naming `where` (the source) for an
        unknown status or a bad status_date."""
        out = {k: _text(raw.get(k), where, k) for k in _FIELDS}
        status = out["status"] or DEFAULT_STATUS
        if status not in STATUS_VALUES:
            raise SourceStatusError(f"{where}: status {status!r} must be one of {list(STATUS_VALUES)}")
        if out["status_date"] is not None and not validtime.is_valid_boundary(out["status_date"]):
            raise SourceStatusError(f"{where}: status_date {out['status_date']!r} must be a real date: YYYY, YYYY-MM or YYYY-MM-DD")
        out["status"] = SourceStatus(status)
        return cls(**out)

    @property
    def flags_dependents(self):
        return self.status.flags_dependents

    def columns(self):
        """The five `sources` columns, with the status as the plain string the db stores."""
        return {"status": self.status.value, "status_date": self.status_date, "status_note": self.status_note,
                "edition": self.edition, "original_published_date": self.original_published_date}


def normalize_fields(raw, where):
    """The five status columns from `raw`, validated (see SourceState.from_raw)."""
    return SourceState.from_raw(raw, where).columns()


class Relation(NamedTuple):
    """`source <relation> related`: a directed edge between two sources, by citekey. A plain 3-tuple compares equal."""
    source: str
    relation: str
    related: str


def as_list(value):
    """A list of citekeys from frontmatter/JSON: None -> [], a list as is (wiki-link brackets stripped), a string
    split on commas (an inline `[a, b]` or `a, b`)."""
    if value is None:
        return []
    items = value if isinstance(value, list) else re.split(r",", str(value).strip().strip("[]"))
    out = []
    for item in items:
        if not isinstance(item, str):
            raise SourceStatusError(f"relation target {item!r} must be text")
        item = re.sub(r"^\[\[|\]\]$", "", item.strip().strip('"').strip("'").strip())
        if item:
            out.append(item)
    return out


def check_relations(relations, known_citekeys):
    """Validate (source citekey, relation, related citekey) triples against the citekeys that exist.
    Returns the triples de-duplicated, in input order. Raises SourceStatusError naming the sources for an unknown
    relation, an unknown citekey, a self-relation or a cycle (per relation type)."""
    known = set(known_citekeys)
    seen, out = set(), []
    for a, rel, b in (Relation(*r) for r in relations):
        if rel not in RELATIONS:
            raise SourceStatusError(f"source {a!r}: relation {rel!r} must be one of {list(RELATIONS)}")
        for who in (a, b):
            if who not in known:
                raise SourceStatusError(f"source relation {a!r} {rel} {b!r}: no source has the citekey {who!r}")
        if a == b:
            raise SourceStatusError(f"source {a!r} cannot {rel.replace('-', ' ')} itself")
        if (a, rel, b) not in seen:
            seen.add((a, rel, b))
            out.append(Relation(a, rel, b))
    for rel in RELATIONS:
        graph = {}
        for a, r, b in out:
            if r == rel:
                graph.setdefault(a, []).append(b)
        state = {}   # 1 = on the current path, 2 = fully explored
        for start in list(graph):
            if start in state:
                continue
            path, iters = [start], [iter(graph.get(start, ()))]   # an explicit stack: a long chain must not hit the recursion limit
            state[start] = 1
            while iters:
                nxt = next(iters[-1], None)
                if nxt is None:
                    state[path.pop()] = 2
                    iters.pop()
                elif state.get(nxt) == 1:
                    cycle = path[path.index(nxt):] + [nxt]
                    raise SourceStatusError(f"{rel} cycle among sources: {' -> '.join(cycle)}")
                elif nxt not in state:
                    state[nxt] = 1
                    path.append(nxt)
                    iters.append(iter(graph.get(nxt, ())))
    return out


# ------------------------------------------------------------------ the audit's rule

def latest_replacements(sid, replacers):
    """The newest sources that (transitively) replace `sid`, following `replaces` edges: [] when nothing does.
    A chain A <- B <- C gives [C]. Relations are acyclic (check_relations), but a cycle is guarded anyway."""
    found, seen, stack = [], {sid}, [sid]
    while stack:
        cur = stack.pop()
        nxt = [r for r in replacers.get(cur, ()) if r not in seen]
        if not nxt and cur != sid:
            found.append(cur)
        for r in nxt:
            seen.add(r)
            stack.append(r)
    return sorted(set(found))
