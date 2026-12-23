"""The identity operations every build step shares: which source and which subject a name means.

Application ring: orchestrates the repositories (the build's repository ports) with the pure rules
(`identity_rules`); imports no adapter. Each class here is the ONE definition of its operation: a step that
finds-or-creates a subject or claims a citekey through these, never with its own
SELECT/INSERT. They are constructed per step run, so their caches never survive a step (today's `State`/dict
caches are per run too).

Frozen semantics (tests/test_identity_service.py pins each against the legacy step behaviour):

    Source   citekeys() is a snapshot taken when asked; `claims()` is a snapshot set that a step grows as it
             inserts; an identifier already owned by ANOTHER source is recorded as a conflict and reported, never
             merged; an identifier the same source repeats is ignored.
    Subject  exact name first; the alias table is consulted only when asked (`via_aliases`); only then is a subject
             created, with the given domain or the schema default (`domain=None`). The cache is keyed by the name
             as given and remembers the id the first lookup produced.
"""

__arbor__ = {"ring": "application"}

from typing import Dict, List, Optional, Sequence, Tuple

from knowledge.sources import acquisition_rules
from knowledge.base import build_records as r
from knowledge.sources import identity_rules
from knowledge.base import inputs_port
from knowledge.subjects import subject_rules
from knowledge.sources.sources_port import SourceRepository
from knowledge.subjects.subject_files_port import SubjectRepository
from knowledge.base.build_steps_port import Diagnostics


class SourceNotFound(RuntimeError):
    """A step needs a source that no earlier step created."""


class CitekeyClaims:
    """The citekeys that exist, as a set a step grows while it inserts: `claim` says whether a citekey is new."""
    def __init__(self, known):
        self._known = set(known)

    def claim(self, citekey) -> bool:
        if citekey in self._known:
            return False
        self._known.add(citekey)
        return True


class SourceIdentity:
    def __init__(self, sources: SourceRepository, diagnostics: Diagnostics):
        self._sources = sources
        self._diagnostics = diagnostics

    def citekeys(self) -> Dict[str, r.SourceId]:
        """citekey -> id as of now (a copy: later inserts do not show up in it)."""
        return dict(self._sources.citekeys())

    def claims(self) -> CitekeyClaims:
        return CitekeyClaims(self._sources.citekeys())

    def lookup(self, citekey: str) -> Optional[r.SourceId]:
        return self._sources.find(citekey)

    def require(self, citekey: str, hint: str) -> r.SourceId:
        """The id of the source with this citekey, or SourceNotFound ("source citekey not found: K (hint)")."""
        found = self._sources.find(citekey)
        if found is None:
            raise SourceNotFound(f"source citekey not found: {citekey} ({hint})")
        return found

    def attach_identifiers(self, source_id: r.SourceId, citekey: Optional[str],
                           pairs: Sequence[Tuple[str, str]]) -> List[r.IdentifierConflict]:
        """Record (scheme, value) pairs for a source, in order. A pair another source owns becomes a conflict row
        and a warning, and is returned; nothing is merged."""
        conflicts = []
        for scheme, value in pairs:
            owner = self._sources.identifier_owner(scheme, value)
            if owner is None:
                self._sources.add_identifier(source_id, scheme, value)
            elif owner.source_id != source_id:
                self._sources.record_identifier_conflict(source_id, scheme, value, owner.source_id)
                conflicts.append(r.IdentifierConflict(scheme, value, owner.citekey))
                self._diagnostics.emit(identity_rules.identifier_conflict_warning(scheme, value, owner.citekey, citekey))
        return conflicts

    def link_authors(self, source_id: r.SourceId, author_string: Optional[str]) -> None:
        for name, order in identity_rules.author_links(author_string):
            self._sources.link_author(source_id, name, order)

    def vault_file(self, path: Optional[str], inputs: inputs_port.Inputs) -> Optional[r.VaultFileId]:
        """The vault_files id for `path`, its fixity and custodial record written the first time a build sees it.
        A file that cannot be read is recorded as 'missing' by the inputs; this never raises for a bad path.
        None for an empty path."""
        if not path:
            return None
        state = self._sources.vault_file(path)
        if state is not None and state.file_state is not None:
            return state.id          # recorded this build: a file is hashed and read once, not once per fact
        file_id = state.id if state is not None else self._sources.add_vault_file(path)
        self._sources.record_vault_file_fixity(file_id, fixity_of(inputs, path))
        return file_id


def fixity_of(inputs: inputs_port.Inputs, path: str) -> r.FileFixity:
    """Fingerprint first, then the file attributes (a no-op off macOS), as the legacy helper does."""
    fp = inputs.fingerprint(path)
    acq = inputs.acquisition({k: None for k in acquisition_rules.COLUMNS}, path)
    return r.FileFixity(fp.get("content_sha256"), fp.get("size_bytes"), fp.get("file_mtime"), fp.get("mime_type"),
                        fp.get("file_state"), acq.get("acquired_at"), acq.get("acquired_via"), acq.get("where_from"),
                        acq.get("acquired_note"))
