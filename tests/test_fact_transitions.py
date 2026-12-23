"""What a fact may become, enforced where every revision is planned, whoever asks for it (a lifecycle command, the
review page, or a later database write path)."""
import pytest

from knowledge.base.fact_state import FactState
from test_fact_revisions import world, entry, T1, T2, T3  # noqa: F401  (world is a fixture)
from appctx import system_clock

ALLOWED = {"pending": {"pending", "active", "retracted"},
           "active": {"active", "superseded", "retracted"},
           "superseded": {"superseded", "active", "retracted"},
           "retracted": {"retracted", "active"}}
STATUSES = tuple(ALLOWED)


def state(status, **kw):
    kw.setdefault("superseded_by", "other" if status == "superseded" else None)
    return FactState(status=status, **kw)


@pytest.mark.parametrize("before", STATUSES)
@pytest.mark.parametrize("after", STATUSES)
def test_the_status_machine(before, after):
    problem = state(before).why_not_become(state(after), "k")
    assert (problem is None) is (after in ALLOWED[before]), problem


def test_superseded_exactly_when_something_replaces_it_and_never_itself():
    active = state("active")
    assert active.why_not_become(state("superseded", superseded_by=None), "k")
    assert active.why_not_become(state("active", superseded_by="other"), "k")
    assert active.why_not_become(state("superseded", superseded_by="k"), "k")


def test_a_retracted_fact_keeps_its_statement():
    old = state("retracted", statement="a")
    assert old.why_not_become(state("retracted", statement="b"), "k")
    assert old.why_not_become(state("retracted", statement="a", visibility="private"), "k") is None
    assert old.why_not_become(state("active", statement="b"), "k") is None          # restoring may correct it


def add(world, key, changes):
    return world.rs.append_revision(key, changes, "r", "cli", data_dir=world.env.data_dir, clock=system_clock())


def test_every_writer_is_held_to_the_rules(world):
    world.seed(general=[entry("a", statement="A."), entry("b", statement="B."), entry("c", statement="C.")])
    assert not add(world, "a", {"status": "pending"}).ok                             # back to pending
    assert add(world, "a", {"status": "superseded", "superseded_by": "b"}).ok
    loop = add(world, "b", {"status": "superseded", "superseded_by": "a"})
    assert not loop.ok and "cycle" in loop.errors[0]
    assert add(world, "c", {"status": "retracted"}).ok
    gone = add(world, "b", {"status": "superseded", "superseded_by": "c"})
    assert not gone.ok and "retracted" in gone.errors[0]
    assert not add(world, "c", {"statement": "Rewritten."}).ok
