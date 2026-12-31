"""Port for editing the persisted subject hierarchy: the I/O only. What an edit does to the entries is in subject_rules.
Reading the file as values is `subject_files_port.SubjectRepository.read_file`; this port is only what the subject
commands (subjects_service) use."""

__arbor__ = {"ring": "domain_services"}

from typing import Any, Mapping, Optional, Protocol, Sequence
from knowledge.base.private_git_port import PrivateGit
from knowledge.base import build_records as r
from knowledge.subjects import subject_rules


class SubjectFiles(Protocol):
    def edit_file(self, edit, what, message, allow_dirty=False, dry_run=False, *, path, git: PrivateGit) -> Any: ...


class SubjectMerge(Protocol):
    """The changes to which subjects there are."""
    def merge(self, old, into, dry_run=False) -> Any: ...
    def rename(self, edit, old, new, what, message, allow_dirty=False, dry_run=False, *, path,
               git: PrivateGit) -> Any:
        """`edit` is the file edit that renames `old` to `new`."""


class SubjectDirectory(Protocol):
    """Resolve or create subjects without requiring hierarchy editing operations."""

    def find_by_name(self, name: str) -> Optional[r.SubjectId]: ...
    def find_by_alias(self, alias: str) -> Optional[r.SubjectId]:
        """The canonical subject an alias belongs to."""
    def add(self, name: str, domain: Optional[str] = None) -> r.SubjectId:
        """Insert a subject; `domain` None leaves the column to the schema default."""


class SubjectRepository(SubjectDirectory, Protocol):
    """The subject directory plus hierarchy and source-file operations."""

    def ensure(self, name: str, domain: str) -> None:
        """INSERT OR IGNORE: an existing subject keeps the domain it has."""
    def ids_by_name(self) -> Mapping[str, r.SubjectId]: ...
    def set_hierarchy(self, subject_id: r.SubjectId, parent_id: Optional[r.SubjectId], relation: str,
                      description: Optional[str], deprecated: bool) -> None: ...
    def set_replacement(self, subject_id: r.SubjectId, replaced_by_id: r.SubjectId) -> None: ...
    def add_alias(self, subject_id: r.SubjectId, alias: str) -> None:
        """Raises AliasRejected when the alias is not unique."""
    def count_with_parent(self) -> int: ...
    def count_aliases(self) -> int: ...
    def count_deprecated(self) -> int: ...
    def read_file(self, path: str) -> Optional[Sequence[subject_rules.Subject]]:
        """subjects.json as values, None when the file is absent; a bad file raises subject_rules.SubjectsError."""


class AliasRejected(Exception):
    """The alias equals a subject name or another alias (the table's uniqueness refused it); `reason` is the
    store's own message, which the step puts into its error."""
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason
