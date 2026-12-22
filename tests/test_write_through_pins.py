"""What every review and lifecycle operation sends to the revision store: the key, the changes, who asked, the
`data_dir` override and the `expect` precondition. The services write through a port; these pins hold whatever
sits between them and `revisions_store.append_revision`."""
import json
import os
import shutil

import pytest

from test_fact_revisions import world, entry, T1, T2, T3  # noqa: F401  (world is a fixture)
from test_review import rw, pend  # noqa: F401  (rw is a fixture)
from test_lifecycle import lw  # noqa: F401  (fixture)
from appctx import app, fixed_clock

OPERATIONS = {
    "approve": (lambda a, kw: a.review.approve("p", reason="why", **kw),
                "p", {"status": "active"}, {"status": "pending"}),
    "reject": (lambda a, kw: a.review.reject("p", "why", **kw),
               "p", {"status": "retracted"}, {"status": "pending"}),
    "retract": (lambda a, kw: a.lifecycle.retract("a", "why", **kw),
                "a", {"status": "retracted", "superseded_by": None}, None),
    "supersede": (lambda a, kw: a.lifecycle.supersede("a", "b", "why", **kw),
                  "a", {"status": "superseded", "superseded_by": "b"}, None),
    "set_visibility": (lambda a, kw: a.lifecycle.set_visibility("a", "private", "why", **kw),
                       "a", {"visibility": "private"}, None),
    "edit_fact": (lambda a, kw: a.lifecycle.edit_fact("a", "why", statement="Reworded.", **kw),
                  "a", {"statement": "Reworded."}, {"status": "active", "statement": "A."}),
}


@pytest.mark.parametrize("name", sorted(OPERATIONS))
def test_each_operation_saves_one_revision_in_the_data_dir_it_was_given(lw, tmp_path, monkeypatch, name):
    w = lw
    w.seed(general=[entry("a", statement="A.", visibility="normal"), entry("b", statement="B."), pend("p")])
    other = str(tmp_path / "other")
    shutil.copytree(w.env.data_dir, other)
    calls, real = [], w.rs.append_revision

    def spy(source_key, changes, reason, via, session_id=None, data_dir=None, revisions_path=None, expect=None, *, clock):
        calls.append((source_key, dict(changes), reason, via, session_id, data_dir, revisions_path,
                      None if expect is None else dict(expect), clock.now_iso()))
        return real(source_key, changes, reason, via, session_id, data_dir, revisions_path, expect, clock=clock)
    monkeypatch.setattr(w.rs, "append_revision", spy)
    operation, key, changes, expect = OPERATIONS[name]
    clock = fixed_clock(T3)

    result = operation(app(clock=clock), dict(via="mcp", session_id="s-1", data_dir=other, commit=False))

    assert result.ok, result
    (call,) = calls
    assert call[:7] == (key, changes, "why", "mcp", "s-1", other, None)
    assert call[8] == clock.now_iso()
    if expect is not None:
        assert call[7] == expect
    with open(os.path.join(other, "fact_revisions.jsonl"), encoding="utf-8") as f:
        assert [json.loads(line)["source_key"] for line in f] == [key]
    assert not os.path.exists(w.log)    # the default data dir is untouched
