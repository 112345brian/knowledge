"""Port for reading and editing the persisted privacy rules (the CLI services' side).

`load_rules` is the foundation's `privacy_rules_port.PrivacyRepository.load_rules` (same name, same `path`
parameter; a test pins the two together): the editing services call only it, not the repository's database
methods, so they declare just that slice. The rest is file editing the foundation contract has no use for.
"""

__arbor__ = {"ring": "domain_services"}

from typing import Any, Protocol
from knowledge.base import build_records as r
from knowledge.privacy import privacy


class Rules(Protocol):
    def load_rules(self, path) -> Any: ...
    def save_rules(self, rules, path) -> None: ...
    def data_dir_of(self, path) -> str: ...
    def existing_ancestor(self, directory) -> str: ...
    def make_dirs(self, directory) -> None: ...
    def rules_file_exists(self, path) -> bool: ...


class PrivacyRepository(Protocol):
    def load_rules(self, path: str) -> privacy.Rules:
        """The privacy rules file; an absent file is empty rules, a corrupt one raises."""
    def apply_rules(self, rules: privacy.Rules) -> r.PrivacyOutcome:
        """Raise-only re-application to every fact; also tags subjects. Does not commit."""
    def raise_history_of_private_facts(self) -> None:
        """Every revision snapshot of a private fact becomes private too (history is never more visible)."""
