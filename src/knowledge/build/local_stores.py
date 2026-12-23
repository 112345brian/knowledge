"""Adapter for `step_stores_port.StepStores`: the privacy, entity, subject, revision, claims and source stores, by name."""

__arbor__ = {"ring": "infrastructure"}

from knowledge.claims import claims_store
from knowledge.entities import entity_repository_store
from knowledge.build import fact_ingest_store
from knowledge.entities import privacy_store
from knowledge.facts import revisions_store
from knowledge.sources import source_repository_store
from knowledge.subjects import subject_repository_store


def load_privacy_rules(path):
    return privacy_store.load_rules(path)


def apply_privacy_rules(con, rules):
    return privacy_store.apply_rules_to_db(con, rules)


def entity_repository(con):
    return entity_repository_store.SqliteEntityRepository(con)


def subject_repository(con):
    return subject_repository_store.SqliteSubjects(con)


def insert_claim(cur, claim):
    return claims_store.insert_claim(cur, claim)


def link_claim_premise(cur, claim_id, premise):
    return claims_store.link_claim_premise(cur, claim_id, premise)
def source_repository(con):
    return source_repository_store.SqliteSourceRepository(con)
def fact_repository(con):
    return fact_ingest_store.SqliteFactRepository(con)
def revision_writer(con):
    return fact_ingest_store.SqliteFactRevisions(con)
def unit_of_work(con):
    return fact_ingest_store.SqliteUnitOfWork(con)
def revision_repository(con):
    return revisions_store.SqliteRevisionRepository(con)
def privacy_repository(con):
    return privacy_store.SqlitePrivacyRepository(con)
