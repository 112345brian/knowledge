"""Adding a fact, one contract for both storages: the single add, the batch and the memory migration run against the
files and against a database that is the source of truth, and the rules give the same answer."""
import codebase
from codebase import CODE_ROOT as CODE
import ast
import dataclasses
import importlib
import json
import os
import sqlite3

import pytest

from knowledge.app import database_facts
from knowledge.facts import new_fact
from knowledge.base import paths
from knowledge.app import wiring
from appctx import app
from test_fact_repository import database_repository
from test_fact_revisions import REPO, world, entry  # noqa: F401  (world is a fixture)

SEED = [entry("a", statement="Recorded.", date_added="2026-09-01", visibility="normal")]


class Database:
    """`FactRepositories` over one live database, composed as the application would."""

    def __init__(self, path, directory):
        self.path, self.directory = path, directory

    def open(self, data_dir, db=None, facts_file=None):
        return database_facts.compose(paths.load(), db_path=self.path, db_dir=self.directory)


class Storage:
    def __init__(self, world, tmp_path, kind):
        self.world, self.kind = world, kind
        self.db = database_repository(world, tmp_path).path           # sources and subjects, as built
        self.facts = os.path.join(world.env.data_dir, "general_facts.json")
        container = app()
        files = container.add_fact.deps.fact_repositories
        self.repositories = files if kind == "files" else Database(self.db, str(tmp_path))
        self.add_fact = self._bind(container.add_fact, ("validate_fact", "build_entry", "resolve_privacy",
                                                        "canonicalize_subject", "append_fact", "record_fact"))
        self.facts_batch = self._bind(container.facts_batch, ("add_facts",), add_fact=self.add_fact)
        self.migrate_memory = self._bind(container.migrate_memory, ("migrate",), add_fact=self.add_fact)

    def _bind(self, api, names, **changes):
        service = importlib.import_module(type(api.deps).__module__)
        deps = dataclasses.replace(api.deps, fact_repositories=self.repositories, **changes)
        return wiring.bind_all(service, deps, names)

    def stored(self):
        """{statement: (subject, status, visibility)} of every fact."""
        snapshot = self.repositories.open(self.world.env.data_dir, self.db, self.facts).load().snapshot
        return {s["statement"]: (snapshot.subjects[k], s["status"], s["visibility"])
                for k, s in snapshot.states.items()}

    def add(self, statement, subject="alpha", **kw):
        kw.setdefault("no_decay", True)
        kw.setdefault("recheck_rationale", "no decay")
        return self.add_fact.record_fact(new_fact.NewFact(statement, subject, "low", **kw), data_path=self.facts,
                                         db_path=self.db)

    def add_batch(self, *items):
        full = [{"subject": "alpha", "no_decay": True, "recheck_rationale": "no decay", **item} for item in items]
        return self.facts_batch.add_facts(full, data_dir=self.world.env.data_dir, db_path=self.db)

    def rules(self, text):
        with open(os.path.join(self.world.env.data_dir, "privacy_rules.json"), "w") as f:
            f.write(text)


@pytest.fixture(params=["files", "database"])
def storage(request, world, tmp_path):  # noqa: F811
    world.seed(general=SEED)
    return Storage(world, tmp_path, request.param)


def test_a_new_fact_is_recorded_pending_and_private(storage):
    result = storage.add("Fresh.")
    assert result.ok, result.added.errors
    assert storage.stored()["Fresh."] == ("alpha", "pending", "private")


def test_a_fact_under_a_new_subject_is_private_whatever_was_asked(storage):
    assert storage.add("Fresh.", "brand-new", visibility="normal").ok
    assert storage.stored()["Fresh."] == ("brand-new", "pending", "private")


def test_the_privacy_rules_raise_and_a_broken_rules_file_adds_nothing(storage):
    storage.rules(json.dumps({"version": 1, "keywords": ["zebra"]}))
    assert storage.add("A zebra.", visibility="normal").ok
    assert storage.stored()["A zebra."][2] == "private"
    storage.rules("{broken")
    result = storage.add("Another.")
    assert not result.ok and "not valid JSON" in result.added.errors[0]
    storage.rules("{}")
    assert "Another." not in storage.stored()


def test_a_repeat_is_refused_with_the_same_words(storage):
    result = storage.add("  recorded. ")
    assert not result.ok and "already recorded as a (same subject and statement)" in result.added.errors[0]
    assert len(storage.stored()) == 1


@pytest.mark.parametrize("kw, word", [({"statement": " "}, "statement is empty"),
                                      ({"statement": "S.", "source_citekey": "nobody"}, "not found in sources table"),
                                      ({"statement": "S.", "recheck_by": "2027-01-01"}, "contradict")])
def test_an_invalid_fact_is_refused_and_not_written(storage, kw, word):
    result = storage.add(**kw)
    assert not result.ok and word in result.added.errors[0]
    assert len(storage.stored()) == 1


def test_auto_approval_is_the_same_in_both(storage):
    checked = dict(auto_approval="quote found word for word at https://example.org", is_personal=False,
                   visibility="normal")
    assert storage.add("Public.", **checked).ok
    assert storage.add("Personal.", **{**checked, "is_personal": True}).ok
    stored = storage.stored()
    assert stored["Public."][1:] == ("active", "normal") and stored["Personal."][1] == "pending"


def test_a_batch_saves_what_it_can_and_skips_repeats(storage):
    result = storage.add_batch({"statement": "One."}, {"statement": "Recorded."}, {"statement": "one."})
    assert [i.outcome for i in result.items] == ["saved", "duplicate", "duplicate"], result.errors
    assert storage.stored()["One."] == ("alpha", "active", "normal") and len(storage.stored()) == 2
    assert result.total == 2


def test_an_invalid_item_saves_none_of_the_batch(storage):
    result = storage.add_batch({"statement": "One."}, {"statement": " "})
    assert [i.outcome for i in result.items] == ["not_saved", "invalid"]
    assert len(storage.stored()) == 1


def test_the_memory_migration_adds_once(storage, tmp_path):
    project = tmp_path / "memory" / "p1" / "memory"
    project.mkdir(parents=True)
    (project / "likes.md").write_text("---\nname: likes\ndescription: Likes tea.\nmetadata:\n  type: user\n---\nTea.\n")

    def run():
        return storage.migrate_memory.migrate(root=str(tmp_path / "memory"), data_path=storage.facts,
                                              db_path=storage.db)
    first = run()
    assert [f.action for f in first.files] == ["added"], [f.detail for f in first.files]
    assert len(storage.stored()) == 2
    assert [f.action for f in run().files] == ["unchanged"] and len(storage.stored()) == 2


# ---------------------------------------------------------------- a repeat of any fact, wherever it is filed

OLD = {"subject": "alpha", "statement": "Old news.", "trust_level": "low", "date_added": "2026-09-01"}


@pytest.fixture(params=["files", "database"])
def old(request, world, tmp_path):  # noqa: F811
    """A fact recorded outside general_facts.json."""
    world.seed(general=SEED)
    with open(os.path.join(world.env.data_dir, "facts_batch2.json"), "w") as f:
        json.dump([OLD], f)
    return Storage(world, tmp_path, request.param)


def test_a_single_add_refuses_a_repeat_of_a_fact_in_another_file(old):
    result = old.add("old  NEWS.")
    assert not result.ok and "already recorded as legacy-" in result.added.errors[0], result.added.errors
    assert len(old.stored()) == 2


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_batch_reports_each_repeat_of_a_fact_in_another_file(old, dry_run):
    items = [{"subject": "alpha", "statement": s, "no_decay": True, "recheck_rationale": "r"}
             for s in ("Old news.", "Fresh.")]
    result = old.facts_batch.add_facts(items, data_dir=old.world.env.data_dir, db_path=old.db, dry_run=dry_run)
    assert [i.outcome for i in result.items] == ["duplicate", "would_save" if dry_run else "saved"], result.errors
    assert result.items[0].errors == ["already present (same subject and statement)"]


def test_an_unreadable_fact_file_adds_nothing(world, tmp_path):  # noqa: F811
    world.seed(general=SEED)
    storage = Storage(world, tmp_path, "files")
    with open(os.path.join(world.env.data_dir, "facts_batch3.json"), "w") as f:
        f.write("{broken")
    single = storage.add("Fresh.")
    batch = storage.add_batch({"statement": "Fresh."})
    assert not single.ok and "facts_batch3.json" in single.added.errors[0]
    assert [i.outcome for i in batch.items] == ["not_saved"] and "facts_batch3.json" in batch.errors[0]
    with open(storage.facts) as f:
        assert len(json.load(f)) == 1


def _directory(path):
    os.remove(path)
    os.mkdir(path)


def _bytes(data):
    def write(path):
        with open(path, "wb") as f:
            f.write(data)
    return write


@pytest.mark.parametrize("name", ["facts_batch3.json", "general_facts.json"])
@pytest.mark.parametrize("spoil", [_directory, _bytes(b"\xff\xfe["), _bytes(b'[{"subject": "alpha", "statement": 5}]'),
                                   _bytes(b'[{"subject": ["x"], "statement": "S."}]')],
                         ids=["not-a-file", "not-utf8", "number-statement", "list-subject"])
def test_every_unreadable_fact_file_is_the_same_refusal(world, tmp_path, name, spoil):  # noqa: F811
    world.seed(general=SEED)
    storage = Storage(world, tmp_path, "files")
    spoil(os.path.join(world.env.data_dir, name))
    single = storage.add("Fresh.")
    assert not single.ok
    assert name in single.added.errors[0] and "could not write" not in single.added.errors[0]
    item = {"subject": "alpha", "statement": "Fresh.", "no_decay": True, "recheck_rationale": "r"}
    for dry_run in (True, False):
        batch = storage.facts_batch.add_facts([item], data_dir=world.env.data_dir, db_path=storage.db, dry_run=dry_run)
        assert [i.outcome for i in batch.items] == ["not_saved"] and name in batch.errors[0], batch.errors


def test_a_batch_reads_the_subjects_file_a_fixed_number_of_times(world, tmp_path, monkeypatch):  # noqa: F811
    from knowledge.subjects import subjects_store
    names = [f"s{i}" for i in range(20)]
    world.seed(general=[entry(n, subject=n, statement=n, date_added="2026-09-01") for n in names])
    with open(os.path.join(world.env.data_dir, "subjects.json"), "w") as f:
        json.dump({"subjects": [{"name": n} for n in names]}, f)
    storage = Storage(world, tmp_path, "files")
    reads, real = [], subjects_store.read_file
    monkeypatch.setattr(subjects_store, "read_file", lambda path: reads.append(path) or real(path))

    def count(size, tag):
        del reads[:]
        assert storage.add_batch(*[{"subject": "s0", "statement": f"{tag}{i}"} for i in range(size)]).total
        return len(reads)
    assert count(10, "b") - count(1, "a") <= 9          # one per item for its own subject, none per recorded fact


def test_files_count_a_fact_filed_under_an_alias_for_its_canonical_subject(world, tmp_path):  # noqa: F811
    """As the build does, which files a general_facts.json entry under the canonical subject (#43)."""
    world.seed(general=[*SEED, entry("old", subject="alf", statement="Old news.", date_added="2026-09-01")])
    with open(os.path.join(world.env.data_dir, "subjects.json"), "w") as f:
        json.dump({"subjects": [{"name": "alpha", "aliases": ["alf"]}]}, f)
    result = Storage(world, tmp_path, "files").add("Old news.")
    assert not result.ok and "already recorded as old" in result.added.errors[0], result.added.errors


def test_the_memory_migration_tells_facts_apart_by_file_not_statement(old, tmp_path):
    project = tmp_path / "memory" / "p1" / "memory"
    project.mkdir(parents=True)
    (project / "n.md").write_text("---\nname: n\ndescription: Recorded.\nmetadata:\n  type: user\n---\nx\n")
    before = len(old.stored())
    report = old.migrate_memory.migrate(root=str(tmp_path / "memory"), data_path=old.facts, db_path=old.db)
    assert [f.action for f in report.files] == ["added"] and len(old.stored()) == before + 1


# ---------------------------------------------------------------- what only the database has to get right

@pytest.fixture
def database(world, tmp_path):  # noqa: F811
    world.seed(general=SEED)
    storage = Storage(world, tmp_path, "database")
    con = sqlite3.connect(storage.db)
    con.execute("INSERT INTO sources (citekey, name, source_type) VALUES ('doe2020', 'Doe', 'primary')")
    con.commit()
    con.close()
    return storage


def rows(storage, sql):
    con = sqlite3.connect(storage.db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_the_fact_its_citation_and_revision_one_are_written_together(database):
    assert database.add("Cited.", source_citekey="doe2020", source_locator="p. 3", source_quote="so it says").ok
    assert rows(database, "SELECT f.statement, s.citekey, fs.locator, fs.quote, r.revision, r.statement "
                          "FROM facts f JOIN fact_sources fs ON fs.fact_id = f.id JOIN sources s ON s.id = fs.source_id "
                          "JOIN fact_revisions r ON r.fact_id = f.id") == [
        ("Cited.", "doe2020", "p. 3", "so it says", 1, "Cited.")]
    assert os.path.exists(os.path.join(os.path.dirname(database.db), "knowledge-normal.db"))


def test_a_second_entry_that_cannot_be_inserted_takes_the_first_with_it(database):
    repository = database.repositories.open(database.world.env.data_dir)
    good = database.add_fact.build_entry(new_fact.NewFact("Good.", "alpha", "low", no_decay=True,
                                                          recheck_rationale="r"))
    added = repository.begin().change.append_records([good, {**good, "statement": "Same key."}])
    assert not added.ok and "duplicate source_key" in added.errors[0]
    assert "Good." not in database.stored()


def test_a_fact_saved_but_not_published_is_reported(database, monkeypatch):
    def fail(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr("knowledge.normaltier.normal_db_service.build_normal_atomic", fail)
    result = database.add("Fresh.")
    assert result.ok and "disk full" in result.commit_error
    assert "Fresh." in database.stored()


def test_a_database_built_from_files_takes_no_new_fact(database):
    con = sqlite3.connect(database.db)
    con.execute("PRAGMA application_id = 0")
    con.close()
    result = database.add("Fresh.")
    assert not result.ok and "built from files" in result.added.errors[0]
    assert "Fresh." not in database.stored()


# ---------------------------------------------------------------- a new answer of the port cannot be dropped

SERVICES = ("add_fact_service.py", "facts_batch_service.py", "migrate_memory_service.py")


def dropped_answers(source):
    """Calls to the port whose answer the function never reads: `append_records` must have `.ok` read, `publish`
    must have `.problem` read, and `append_fact` must be kept or returned."""
    offenders = []
    for fn in [n for n in ast.walk(codebase.parse(source)) if isinstance(n, ast.FunctionDef)]:
        returned = {r.value for r in ast.walk(fn) if isinstance(r, ast.Return)}
        kept = {a.value: a.targets[0] for a in ast.walk(fn) if isinstance(a, ast.Assign)}
        read = {(n.value.id, n.attr) for n in ast.walk(fn)
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
        for call in [n for n in ast.walk(fn) if isinstance(n, ast.Call)]:
            name = getattr(call.func, "attr", getattr(call.func, "id", None))
            need = {"append_records": "ok", "publish": "problem", "append_fact": None}
            if name not in need or call in returned:
                continue
            if isinstance(kept.get(call), ast.Attribute):    # stored on a result object: the caller reads it
                continue
            target = getattr(kept.get(call), "id", None)
            if target is None or (need[name] and (target, need[name]) not in read):
                offenders.append(f"{fn.name}:{call.lineno} drops the answer of {name}")
    return offenders


def test_every_add_service_reads_what_the_repository_answers():
    for name in SERVICES:
        with open(codebase.path(name), encoding="utf-8") as f:
            assert dropped_answers(f.read()) == [], name


@pytest.mark.parametrize("body", ["c.append_records(rows)", "x = c.append_records(rows)\n    print(x.total)",
                                  "c.publish('m')", "append_fact(deps, e)"])
def test_the_scan_sees_a_dropped_answer(body):
    assert dropped_answers(f"def f(c, rows, deps, e):\n    {body}\n")
