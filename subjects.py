"""Composition root for subject command use cases."""

__arbor__ = {"ring": "composition"}

import database_curation
import entity_queries_store
import live_storage
import private_git
import subjects_service
from wiring import bind_all

API = {"known": "known_subjects", "rows": "rows", "detail": "detail", "alias": "alias", "describe": "describe",
       "deprecate": "deprecate", "merge": "merge",
       "parent": "parent", "rename": "rename"}


def compose(locations, clock):
    """The subject API wired to the real adapters for these `locations`: the database's subjects when it is the
    source of truth, else subjects.json."""
    files = database_curation.ConfiguredSubjectFiles(locations, clock)
    deps = subjects_service.SubjectsDeps(git=private_git, subject_files=files, subject_merge=files,
                                         entity_queries=entity_queries_store,
                                         rules=live_storage.ConfiguredRules(locations), locations=locations)
    return bind_all(subjects_service, deps, API)
