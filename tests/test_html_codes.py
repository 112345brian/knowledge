"""A writer that sends `&lt;` for `<` must not get it stored: the quote check then never matches the page."""
import pytest

from knowledge.facts.new_fact import NewFact
from knowledge.review.lifecycle_rules import validate_edit
from knowledge.sources.quote_check_rules import quote_problem

PAGE = "The groups differed in lean mass gain by a clear margin (p < 0.001) after training."
SENT = "The groups differed in lean mass gain by a clear margin (p &lt; 0.001) after training."


def fact(**over):
    return NewFact(**{"statement": "p &lt; 0.001 &amp; n &gt; 20", "subject": "x", "trust_level": "low", **over})


def test_a_new_fact_holds_the_signs_not_their_codes():
    f = fact(source_quote=SENT)
    assert f.statement == "p < 0.001 & n > 20"
    assert f.source_quote == PAGE
    assert quote_problem(f.source_quote, PAGE) is None


def test_an_edit_does_the_same():
    out, errors = validate_edit({"statement": "a &lt; b", "source_quote": SENT})
    assert not errors and out == {"statement": "a < b", "source_quote": PAGE}


@pytest.mark.parametrize("text, stored", [
    ("&amp;lt; is how HTML writes it", "&lt; is how HTML writes it"),   # one layer only
    ("R&D, AT&T and &nbsp; stay", "R&D, AT&T and &nbsp; stay"),
])
def test_only_one_layer_of_the_three_codes_is_undone(text, stored):
    assert fact(source_quote=text).source_quote == stored


def test_an_absent_quote_stays_absent():
    assert fact().source_quote is None
