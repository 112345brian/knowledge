"""Port for editing the persisted subject hierarchy: the I/O only. What an edit does to the entries is in subject_rules.
Reading the file as values is `build_repositories_port.SubjectRepository.read_file`; this port is only what the subject
commands (subjects_service) use."""

__arbor__ = {"ring": "domain_services"}

from typing import Any, Protocol
from private_git_port import PrivateGit


class SubjectFiles(Protocol):
    def edit_file(self, edit, what, message, allow_dirty=False, dry_run=False, *, path, git: PrivateGit) -> Any: ...


class SubjectMerge(Protocol):
    """The changes to which subjects there are."""
    def merge(self, old, into, dry_run=False) -> Any: ...
    def rename(self, edit, old, new, what, message, allow_dirty=False, dry_run=False, *, path,
               git: PrivateGit) -> Any:
        """`edit` is the file edit that renames `old` to `new`."""
