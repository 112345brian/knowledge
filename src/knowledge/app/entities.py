"""Composition root for entity command use cases."""

__arbor__ = {"ring": "composition"}

from knowledge.app import database_curation
from knowledge.entities import entities_service
from knowledge.recall import entity_queries_store
from knowledge.base import private_git
from knowledge.app.wiring import bind_all

API = {"read_file": "load_entities", "find": "find", "link_counts": "link_counts", "add": "add", "alias": "alias",
       "tag": "tag", "untag": "untag", "migrate_keywords": "migrate_keywords"}


def compose(locations, clock):
    """The entity API wired to the real adapters for these `locations`: the database's entities when it is the
    source of truth, else entities.json."""
    files = database_curation.ConfiguredEntityFiles(locations, clock)
    deps = entities_service.EntitiesDeps(git=private_git, entity_files=files,
                                         entity_reader=files,
                                         entity_migration=database_curation.ConfiguredEntityMigration(locations, clock),
                                         entity_queries=entity_queries_store, locations=locations)
    return bind_all(entities_service, deps, API)
