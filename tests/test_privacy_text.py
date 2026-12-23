"""The privacy rules read every free-text field of a fact wherever they run, not the statement alone: what a
rebuild would raise to private cannot be lowered, edited in, or described as unflagged."""
import inspect
import json
import os

import pytest

from knowledge.review import lifecycle_rules
from knowledge.privacy import privacy
from knowledge.entities import privacy_store
from knowledge.review import review_rules
from test_fact_revisions import world, entry, T3  # noqa: F401  (world is a fixture)
from test_review import rw  # noqa: F401
from test_lifecycle import lw, kw  # noqa: F401
from appctx import app, fixed_clock

RULES = privacy.parse_rules({"keywords": ["zorbak"]})
HIDING_PLACES = ["notes", "trust_rationale", "recheck_rationale", "source_quote", "source_locator", "applies_to"]


@pytest.mark.parametrize("name", HIDING_PLACES)
def test_lowering_is_refused_when_any_text_field_holds_a_listed_word(lw, name):
    w = lw
    w.seed(general=[entry("a", statement="Harmless.", **{name: "told by Zorbak"})])
    with open(os.path.join(w.env.data_dir, "privacy_rules.json"), "w") as f:
        json.dump({"keywords": ["zorbak"]}, f)
    res = app(clock=fixed_clock(T3)).lifecycle.set_visibility("a", "normal", "r", db=w.build(), **kw(w))
    assert res.outcome == "refused" and "zorbak" in res.reason.lower()
    assert not os.path.exists(os.path.join(w.env.data_dir, "fact_revisions.jsonl"))


@pytest.mark.parametrize("name", HIDING_PLACES)
def test_the_review_line_names_the_rule_for_any_text_field(name):
    line = review_rules.visibility_basis("s", "Harmless.", "private", RULES, privacy.free_text({name: "zorbak"}))
    assert line.startswith("private by rule")


@pytest.mark.parametrize("name", ["notes", "trust_rationale", "recheck_rationale", "applies_to"])
def test_an_edit_adding_a_listed_word_to_any_field_raises_visibility(name):
    current = {"statement": "Harmless.", "visibility": "normal"}
    changes, note = lifecycle_rules.privacy_floor_note(current, {name: "zorbak"}, "s", RULES)
    assert changes["visibility"] == "private" and note


def test_the_rebuild_sweep_reads_the_same_fields():
    sql = inspect.getsource(privacy_store._FloorRows.facts_to_scan)
    for name in privacy.TEXT_FIELDS:
        column = {"source_locator": "fs.locator", "auto_approval": None}.get(name, "f." + name)
        assert column is None or column in sql, name
