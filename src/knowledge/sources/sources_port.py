"""Port for sources: where normalized source records come from.

`SourceReader` yields the records of one origin (manual_sources.json, the vault's citation notes, or several composed).
Where sources are kept is `sources_port.SourceRepository`; its SQLite adapter is `source_repository_store`.
"""

__arbor__ = {"ring": "domain_services"}

from typing import List, Mapping, Optional, Protocol

from knowledge.sources.source_record import SourceRecord
from knowledge.sources.source_status import Relation
from knowledge.base import build_records as r


class SourceReader(Protocol):
    def records(self) -> List[SourceRecord]:
        """Every source of this origin, validated. Reads the origin afresh on each call."""
        ...

    def relations(self) -> List[Relation]:
        """Only the relations the origin declares, read afresh (a reader that has no cheaper way re-reads and
        validates everything)."""
        ...


class SourceUnreadable(Exception):
    """The page a fact cites could not be read, so its quote could not be checked."""


class SourcePages(Protocol):
    """The readable text of the page behind a link; raises `SourceUnreadable`."""
    def read(self, url: str) -> str: ...


class SourceRepository(Protocol):
    def citekeys(self) -> Mapping[str, r.SourceId]:
        """citekey -> id for every source that has a citekey, as of this call (a snapshot, not a live view)."""
    def find(self, citekey: str) -> Optional[r.SourceId]: ...
    def add(self, source: r.NewSource) -> r.SourceId:
        """Get-or-create the publisher (when named), then insert the row. A duplicate citekey raises."""
    def identifier_owner(self, scheme: str, value: str) -> Optional[r.IdentifierOwner]: ...
    def add_identifier(self, source_id: r.SourceId, scheme: str, value: str) -> None: ...
    def record_identifier_conflict(self, source_id: r.SourceId, scheme: str, value: str,
                                   owner_source_id: r.SourceId) -> None:
        """INSERT OR IGNORE into source_identifier_conflicts: recording the same conflict twice is not an error."""
    def link_author(self, source_id: r.SourceId, name: str, order: int = 0) -> None:
        """Get-or-create the author by name, then INSERT OR IGNORE the (source, author) pair at `order`."""
    def vault_file(self, path: str) -> Optional[r.VaultFileState]: ...
    def add_vault_file(self, path: str) -> r.VaultFileId: ...
    def record_vault_file_fixity(self, file_id: r.VaultFileId, fixity: r.FileFixity) -> None: ...
    def add_relation(self, relation: r.NewSourceRelation) -> None: ...
    def count_by_status(self) -> Mapping[str, int]: ...
