"""The foundation's contracts: the ports are SQL-free and typed, the fakes satisfy them, and a session and a step
result behave as documented.

`tests/fake_build_repositories.py` is the in-memory world step tests are built on.
"""
import codebase
import ast
import dataclasses
import inspect
import os
import typing

import pytest

from knowledge.base import build_records as r
from knowledge.build import build_port as ports
from knowledge.base import build_steps_port as steps
from knowledge.app import wiring
from fake_build_repositories import (CollectingDiagnostics, FakeState,
                                     fake_session)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE = os.path.join(REPO, "src", "knowledge")
REPOSITORIES = {n: p for n, p in ports.REPOSITORY_PORTS.items() if n != "unit_of_work"}

SQL_WORDS = {"execute", "executemany", "executescript", "cursor", "sql", "query", "queries", "statement_sql", "con",
             "conn", "connection", "cur", "row", "rows", "raw"}


def _methods(proto):
    return wiring._protocol_members(proto)[0]


# ------------------------------------------------------------------------------------------- port shape

@pytest.mark.parametrize("name", sorted(ports.REPOSITORY_PORTS))
def test_a_port_exposes_no_sql_execution_surface(name):
    proto = ports.REPOSITORY_PORTS[name]
    for method, fn in _methods(proto).items():
        assert method.lower() not in SQL_WORDS and "sql" not in method.lower() and "execute" not in method.lower(), \
            f"{name}.{method} looks like a SQL surface"
        for pname in inspect.signature(fn).parameters:
            assert pname not in SQL_WORDS, f"{name}.{method}({pname}): a port takes records and identifiers"
        text = str(typing.get_type_hints(fn))
        assert "sqlite3" not in text and "Cursor" not in text and "Connection" not in text, f"{name}.{method}: {text}"


def test_the_port_modules_import_no_database_or_file_module():
    banned = {"sqlite3", "os", "pathlib", "subprocess", "shutil", "tempfile", "glob", "io", "json"}
    for module in ("build_port", "build_steps_port", "build_records", "identity_rules"):
        tree = codebase.parse(open(codebase.path(module + ".py"), encoding="utf-8").read())
        for node in ast.walk(tree):
            names = [a.name.split(".")[0] for a in node.names] if isinstance(node, ast.Import) else \
                [(node.module or "").split(".")[0]] if isinstance(node, ast.ImportFrom) else []
            assert not banned & set(names), f"{module}.py:{node.lineno} imports {sorted(banned & set(names))}"


def test_every_repository_method_is_annotated():
    for name, proto in REPOSITORIES.items():
        for method, fn in _methods(proto).items():
            hints = typing.get_type_hints(fn)
            params = [p for p in inspect.signature(fn).parameters if p != "self"]
            assert "return" in hints and all(p in hints for p in params), f"{name}.{method} is not fully annotated"


def test_every_record_is_a_frozen_dataclass():
    records = [c for _, c in inspect.getmembers(r, inspect.isclass) if c.__module__ == "knowledge.base.build_records"]
    assert len(records) >= 12
    for cls in records:
        assert dataclasses.is_dataclass(cls) and cls.__dataclass_params__.frozen, cls.__name__  # type: ignore[attr-defined]


def test_the_session_holds_exactly_the_ports_and_is_frozen():
    fields = {f.name for f in dataclasses.fields(ports.RepositorySet)}
    assert fields == set(ports.REPOSITORY_PORTS)
    session = fake_session()
    with pytest.raises(dataclasses.FrozenInstanceError):
        session.facts = None    # type: ignore[misc]


def test_pipeline_session_exposes_commit_only_through_unit_of_work():
    from knowledge.build import build_port
    assert "commit" not in vars(build_port.BuildSession)
    assert {name for name, fn in vars(ports.UnitOfWork).items() if callable(fn) and not name.startswith("_")} == {"commit"}
    assert "unit_of_work" in build_port.BuildSession.__annotations__


# --------------------------------------------------------------------------------------------- the fakes

@pytest.mark.parametrize("name", sorted(ports.REPOSITORY_PORTS))
def test_the_fakes_satisfy_their_ports_by_name_and_signature(name, monkeypatch):
    """Same check wiring.verify applies to production adapters: every protocol member exists and accepts the calls
    the protocol allows (minimal, maximal, by name)."""
    monkeypatch.setitem(wiring.PORT_PROTOCOLS, f"build.{name}", ports.REPOSITORY_PORTS[name])
    assert wiring.conformance_problems(f"build.{name}", getattr(fake_session(), name)) == []


def test_conformance_check_fails_for_a_fake_missing_a_method(monkeypatch):
    monkeypatch.setitem(wiring.PORT_PROTOCOLS, "build.facts", ports.FactRepository)

    class Missing:
        def add(self, fact):
            raise NotImplementedError
    assert any("tally is missing" in p for p in wiring.conformance_problems("build.facts", Missing()))


def test_conformance_check_fails_for_a_fake_missing_an_inherited_method(monkeypatch):
    from typing import Protocol

    class Base(Protocol):
        def inherited(self) -> None: ...

    class Derived(Base, Protocol):
        def own(self) -> None: ...

    class MissingInherited:
        def own(self) -> None:
            pass

    monkeypatch.setitem(wiring.PORT_PROTOCOLS, "build.inherited_test", Derived)
    problems = wiring.conformance_problems("build.inherited_test", MissingInherited())
    assert any("inherited is missing" in problem for problem in problems)


def test_fake_ids_are_allocated_per_table_in_call_order():
    state = FakeState()
    s = fake_session(state)
    ids = [s.sources.add(r.NewSource(f"k{i}", "n", "primary")) for i in range(3)]
    sub = [s.subjects.add(f"s{i}") for i in range(2)]
    assert ids == [1, 2, 3] and sub == [1, 2]
    assert [op[0] for op in state.operations] == ["sources.add"] * 3 + ["subjects.add"] * 2


def test_fake_unit_of_work_counts_commits_in_the_operation_log():
    state = FakeState()
    s = fake_session(state)
    s.subjects.add("a")
    s.unit_of_work.commit()
    s.unit_of_work.commit()
    assert state.commits == 2 and state.operations[-2:] == [("commit",), ("commit",)]


# ------------------------------------------------------------------------------ step result

def test_step_result_needs_exactly_one_bracketed_headline():
    ok = steps.StepResult("s", ("  WARNING", "[s] did it", "  detail"), {"n": 1})
    assert ok.headline == "[s] did it"
    for bad in ((), ("[s] a", "[s] b"), ("[other] a",)):
        with pytest.raises(ValueError):
            steps.StepResult("s", bad, {})
