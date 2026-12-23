"""The merge a refresh performs, on plain rows: what is added, changed and removed, and what is never touched."""
import pytest

from knowledge.cutover import refresh_rules as rules
from knowledge.cutover.refresh_rules import TableSpec


def live(*rows):
    return [{"_rowid": i + 1, **r} for i, r in enumerate(rows)]


MIRROR = TableSpec("m", "mirror", refs=(("source_id", "sources"),), scope="source_id")


def test_an_unchanged_input_changes_nothing_even_with_duplicate_rows():
    rows = [{"id": 1, "source_id": 7, "v": 1}, {"id": 2, "source_id": 7, "v": 1}]
    plan = rules.plan_table(MIRROR, live(*rows), rows)
    assert (plan.inserts, plan.updates, plan.deletes) == ((), (), ())


def test_mirror_removes_only_inside_the_scope_the_scratch_build_speaks_for():
    have = live({"id": 1, "source_id": 7, "v": 1}, {"id": 2, "source_id": 8, "v": 2})
    plan = rules.plan_table(MIRROR, have, [{"id": 1, "source_id": 7, "v": 9}])
    assert [r["v"] for r in plan.inserts] == [9] and [r["v"] for r in plan.deletes] == [1]


@pytest.mark.parametrize("spec", [MIRROR, TableSpec("m", "mirror")])
def test_an_input_that_yields_nothing_removes_nothing(spec):
    assert rules.plan_table(spec, live({"id": 1, "source_id": 7}), []).deletes == ()


def test_insert_never_updates_and_upsert_updates_but_never_deletes():
    have = live({"id": 5, "name": "a", "domain": "old"}, {"id": 6, "name": "gone", "domain": "x"})
    new = [{"id": 1, "name": "a", "domain": "new"}]
    kept = rules.plan_table(TableSpec("s", "insert", ("name",)), have, new)
    assert (kept.updates, kept.deletes, kept.matched) == ((), (), {1: 5})
    changed = rules.plan_table(TableSpec("s", "upsert", ("name",)), have, new)
    assert [c for _, c in changed.updates] == [{"domain": "new"}] and changed.deletes == ()


def test_dates_first_seen_are_not_a_change():
    spec = TableSpec("s", "upsert", ("name",))
    plan = rules.plan_table(spec, live({"id": 1, "name": "a", "created_at": "2020"}), [{"id": 3, "name": "a", "created_at": "2026"}])
    assert plan.updates == ()


def test_refs_are_translated_to_live_ids_and_a_missing_parent_is_refused():
    assert rules.translate(MIRROR, [{"source_id": 1}], {"sources": {1: 40}}) == [{"source_id": 40}]
    with pytest.raises(rules.RefreshError):
        rules.translate(MIRROR, [{"source_id": 2}], {"sources": {1: 40}})


def test_an_alias_of_a_live_subject_is_that_subject():
    spec = rules.CORE_SPECS[0]
    plan = rules.plan_table(spec, live({"id": 4, "name": "body-composition"}), [{"id": 1, "name": "body-comp"}],
                            {"body-comp": 4})
    assert plan.inserts == () and plan.matched == {1: 4}


def test_folded_keys_match_without_case():
    spec = TableSpec("artists", "insert", ("name",), fold=("name",))
    assert rules.plan_table(spec, live({"id": 1, "name": "Low"}), [{"id": 1, "name": "LOW"}]).inserts == ()


def test_removing_most_of_a_large_scope_is_flagged():
    have = live(*({"id": i, "source_id": 1, "v": i} for i in range(50)))
    assert rules.plan_table(MIRROR, have, [{"id": 1, "source_id": 1, "v": 1}]).large_delete
    assert not rules.plan_table(MIRROR, have, have[:40]).large_delete


def test_no_curated_table_has_a_spec():
    curated = {"facts", "fact_revisions", "fact_sources", "fact_entities", "fact_metric_links", "claims",
               "claim_facts", "entities", "entity_aliases", "subject_aliases"}
    from knowledge.app import client_bootstrap
    specs = rules.CORE_SPECS + client_bootstrap.registry().refresh_specs(("concerts", "ratings", "scrobbles", "measurements"))
    assert not curated & {s.table for s in specs}
