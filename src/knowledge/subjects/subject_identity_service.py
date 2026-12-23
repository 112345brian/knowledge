"""Which subject a name means: the one definition of find-or-create, shared by every step that files something.

Application ring (tach layer `application`): it orchestrates `subject_files_port.SubjectRepository` with
`subject_rules`; imports no adapter. Constructed per step run, so its cache never survives a step.

Exact name first; the alias table is consulted only when asked (`via_aliases`); only then is a subject created, with
the given domain or the schema default (`domain=None`). The cache is keyed by the name as given.
"""

__arbor__ = {"ring": "application"}

from typing import Dict, Optional

from knowledge.base import build_records as r
from knowledge.subjects import subject_rules
from knowledge.subjects.subject_files_port import SubjectRepository


class SubjectIdentity:
    def __init__(self, subjects: SubjectRepository):
        self._subjects = subjects
        self._cache: Dict[str, r.SubjectId] = {}

    @property
    def touched(self) -> int:
        """How many distinct names this run has resolved."""
        return len(self._cache)

    def resolve(self, name: str, *, domain: Optional[str] = None, via_aliases: bool = False) -> r.SubjectId:
        """The subject called `name`, created when it does not exist. With `via_aliases`, a name that is an alias
        resolves to its canonical subject before anything is created. `domain=None` leaves the new subject's
        domain to the schema default."""
        if name in self._cache:
            return self._cache[name]
        found, _via = subject_rules.identify(name, self._subjects.find_by_name,
                                             self._subjects.find_by_alias if via_aliases else (lambda _alias: None))
        subject_id = found if found is not None else self._subjects.add(name, domain)
        self._cache[name] = subject_id
        return subject_id
