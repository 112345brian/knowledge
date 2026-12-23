"""The fact ingest use case against fakes of its ports: no database, no file, no clock.

`fact_ingest_service` is handed an in-memory repository, inputs and privacy floor. What it decides (screening,
key checks, duplicates, freshness, provenance, the implicit revision, the order of the writes) is asserted on the
fake's log and on the domain records it returns.
"""
import codebase
import ast
import dataclasses
import os

import pytest

from knowledge.base import build_records as r
from knowledge.build import fact_ingest_decisions as decisions
from knowledge.build import fact_ingest_service as svc
from appctx import synthetic_locations
from fake_build_repositories import FakeFacts, FakeRevisions, FakeSources, FakeState, FakeUnitOfWork
from knowledge.facts.revisions import RevisionError

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE = os.path.join(REPO, "src", "knowledge")
DATA = synthetic_locations().private_data_dir
VAULT = "/vault"


class Repo:
    """The build's in-memory repositories (tests/fake_build_repositories), seen the way these tests read them: the
    facts written in order, the revisions, the source links, the commits and one ordered log."""
    def __init__(self, sources=None, existing_keys=()):
        self.state = FakeState()
        for citekey, source_id in (sources or {}).items():
            self.state.sources[source_id] = r.NewSource(citekey, citekey, "primary")
        for key in sorted(existing_keys):
            self.state.facts[max(self.state.facts, default=0) + 1] = r.NewFact(
                r.SubjectId(1), "Already there.", 0, 1, "low", None, "2026-01-01", "normal", "active", key, "no-decay", "fact")
        self._preexisting = len(self.state.facts)

    @property
    def log(self):
        return self.state.operations

    @property
    def facts(self):
        return list(self.state.facts.values())[self._preexisting:]

    @property
    def revisions(self):
        return self.state.revisions

    @property
    def links(self):
        return [(l.fact_id, l.source_id, l.locator, l.quote) for l in self.state.fact_sources]

    @property
    def committed(self):
        return self.state.commits

    @property
    def writes(self):
        kinds = {"facts.add": "fact", "revisions.insert": "revision", "facts.link_source": "link"}
        return [(kinds[op[0]], op[1] if op[0] == "facts.add" else int(op[1])) for op in self.log if op[0] in kinds]


class FakeIdentity:
    """Subjects by name and alias, and the vault files, as the build's identity operations answer them."""
    def __init__(self, log, names=None, aliases=None):
        self.log, self.ids, self.aliases, self.created, self.vault = log, dict(names or {}), dict(aliases or {}), [], {}

    def subject_id(self, name, domain=None, resolve_aliases=False):
        self.log.append(("subject", name, domain, resolve_aliases))
        found = self.ids.get(name)
        if found is None and resolve_aliases:
            found = self.aliases.get(name)
        if found is None:
            self.created.append((name, domain))
            found = self.ids[name] = max(self.ids.values(), default=0) + 1
        return found

    def vault_file_id(self, path):
        if not path:
            return None
        if path not in self.vault:
            self.log.append(("fingerprint", path))
            self.vault[path] = len(self.vault) + 1
        return self.vault[path]


class FakeInputs:
    def __init__(self, files):
        self.files = files
        self.fingerprinted = []

    def read_json(self, path):
        name = os.path.basename(path)
        if name not in self.files:
            raise FileNotFoundError(path)
        return self.files[name]

    def fingerprint(self, path):
        self.fingerprinted.append(path)
        return {"content_sha256": "f" * 64, "size_bytes": 1, "file_mtime": "t", "mime_type": "text/markdown",
                "file_state": "present"}

    def acquisition(self, row, path):
        return dict(row)


class FakePrivacy:
    def __init__(self, repo, raised=()):
        self.repo, self.raised, self.loaded, self.applied = repo, list(raised), [], []

    def load_privacy_rules(self, path):
        self.repo.log.append(("rules-loaded",))
        self.loaded.append(path)
        return "rules"

    def apply_privacy_rules(self, con, rules):
        self.repo.log.append(("privacy-applied",))
        self.applied.append(rules)
        return {"raised": self.raised, "private_subjects": 0}


def fingerprinted(repo):
    return [e[1] for e in repo.log if e[0] == "fingerprint"]


def world(files, sources=None, existing_keys=(), raised=(), vault=VAULT, names=None, aliases=None, vault_written=None):
    repo = Repo(sources, existing_keys)
    locations = dataclasses.replace(synthetic_locations(), notes_vault=vault, notes_vault_written=vault_written)
    inputs = FakeInputs(files)
    privacy = FakePrivacy(repo, raised)
    repo.identity = FakeIdentity(repo.log, names, aliases)
    st = repo.state
    deps = svc.FactIngestDeps(facts=FakeFacts(st), revision_writer=FakeRevisions(st), sources=FakeSources(st),
                              unit_of_work=FakeUnitOfWork(st), identity=repo.identity, inputs=inputs,
                              privacy_floor=privacy, locations=locations)
    return deps, repo, inputs, privacy


def entry(**kw):
    base = dict(subject="coffee", statement="A statement.", trust_level="low", date_added="2026-01-02",
                freshness="no-decay", recheck_rationale="stable", source_key="k-1")
    base.update(kw)
    return base


FACT_FILES = {n: [] for n in decisions.FACT_FILENAMES}


def fact_files(pilot=(), **others):
    return {**FACT_FILES, "pilot_facts.json": list(pilot), **others}


# ------------------------------------------------------------------ accepted, skipped, ordered

def test_accepted_and_skipped_entries_come_back_as_domain_records():
    deps, repo, _, _ = world({"general_facts.json": [
        entry(source_key="a", statement="Kept."),
        entry(source_key="b", statement="Bad vis.", visibility="public"),
        entry(source_key="c", statement=""),
        entry(source_key="d", statement="Kept too.", subject="tea"),
    ]})
    report = svc.ingest_general_facts(deps, None)
    assert [(i.source_key, i.fact_id, i.subject_id) for i in report.ingested] == [("a", 1, 1), ("d", 2, 2)]
    assert [s.warning is None for s in report.skipped] == [False, True]
    assert report.skipped[0].warning.startswith("  WARNING -- skipping fact with invalid visibility 'public'")
    assert [f.statement for f in repo.facts] == ["Kept.", "Kept too."]
    assert [rev["source_key"] for _, rev in repo.revisions] == ["a", "d"] and all(rev["revision"] == 1 for _, rev in repo.revisions)


def test_the_privacy_floor_is_loaded_first_applied_after_the_last_insert_and_then_committed():
    deps, repo, _, privacy = world({"general_facts.json": [entry(source_key="a"), entry(source_key="b", statement="B.")]},
                                   raised=[(1, "x")])
    report = svc.ingest_general_facts(deps, None)
    kinds = [e[0] for e in repo.log]
    assert kinds[0] == "rules-loaded"
    assert kinds[-3:] == ["revisions.insert", "privacy-applied", "commit"]
    assert privacy.loaded == [deps.locations.privacy_rules()] and report.privacy_raised == 1


def test_a_corrupt_rules_file_fails_before_anything_is_written():
    deps, repo, _, privacy = world({"general_facts.json": [entry()]})
    privacy.load_privacy_rules = lambda path: (_ for _ in ()).throw(ValueError("corrupt rules"))
    with pytest.raises(ValueError, match="corrupt rules"):
        svc.ingest_general_facts(deps, None)
    assert repo.facts == [] and repo.committed == 0


# ------------------------------------------------------------------ build errors

def test_a_duplicate_source_key_fails_the_build():
    deps, repo, _, _ = world({"general_facts.json": [entry(source_key="same"), entry(source_key="same", statement="Other.")]})
    with pytest.raises(ValueError, match="duplicate source_key 'same'"):
        svc.ingest_general_facts(deps, None)


def test_a_key_already_in_the_database_is_a_duplicate():
    deps, _, _, _ = world({"general_facts.json": [entry(source_key="taken")]}, existing_keys={"taken"})
    with pytest.raises(ValueError, match="duplicate source_key 'taken'"):
        svc.ingest_general_facts(deps, None)


@pytest.mark.parametrize("bad,match", [
    (dict(source_key="Not A Key"), "invalid source_key"),
    (dict(extracted_from_sha256="abc"), "invalid extracted_from_sha256"),
    (dict(date_added=None), "invalid `date_added`"),
    (dict(freshness=None, recheck_rationale=None), "no `freshness`"),
    (dict(kind="bogus"), "kind"),
    (dict(valid_from="2026-13-40"), "valid_from|valid"),
])
def test_a_malformed_entry_fails_the_build_not_a_skip(bad, match):
    deps, repo, _, _ = world({"general_facts.json": [entry(**bad)]})
    with pytest.raises((ValueError, RevisionError), match=match):
        svc.ingest_general_facts(deps, None)
    assert repo.facts == [] and repo.committed == 0


# ------------------------------------------------------------------ what each profile decides

def test_general_facts_resolve_aliases_default_the_domain_and_take_their_own_personal_flag():
    deps, repo, _, _ = world({"general_facts.json": [entry(source_key="a", subject="java", domain="food"),
                                                      entry(source_key="b", subject="java", statement="B.", is_personal=False)]},
                             names={"coffee": 7}, aliases={"java": 7})
    svc.ingest_general_facts(deps, None)
    assert [f.subject_id for f in repo.facts] == [7, 7]           # the alias is the canonical subject (#43)
    assert repo.identity.created == []
    assert [f.is_personal for f in repo.facts] == [1, 0]
    assert repo.log.count(("subject", "java", "food", True)) == 1  # the subject is asked for once per name

    deps, repo, _, _ = world({"general_facts.json": [entry(source_key="n", subject="tea", domain="food")]})
    svc.ingest_general_facts(deps, None)
    assert repo.identity.created == [("tea", "food")]


def test_fact_files_do_not_resolve_aliases_and_derive_the_personal_flag_and_origin_note():
    note = f"{VAULT}/Health/Sleep.md"
    deps, repo, inputs, _ = world(fact_files(pilot=[
        entry(source_key="a", statement="He sleeps eight hours.", notes=f"{note}, extracted"),
        entry(source_key="b", statement="Water is wet.", notes="nothing"),
    ]))
    svc.ingest_fact_files(deps, None)
    assert repo.identity.created == [("coffee", None)]
    assert [f.is_personal for f in repo.facts] == [1, 0]
    assert [f.origin_file_id for f in repo.facts] == [1, None]
    assert fingerprinted(repo) == [note]


def test_origin_notes_are_matched_and_stored_as_the_vault_is_written_in_the_config():
    """the config file says `~/vault`; the notes cite `~/vault/...`. The expanded path is for reading files only."""
    note = "~/vault/Health/Sleep.md"
    deps, repo, _, _ = world(fact_files(pilot=[entry(source_key="a", statement="He sleeps eight hours.",
                                                      notes=f"{note}, extracted")]),
                             vault="/home/u/vault", vault_written="~/vault")
    svc.ingest_fact_files(deps, None)
    assert fingerprinted(repo) == [note] and [f.origin_file_id for f in repo.facts] == [1]


def test_fact_files_do_not_resolve_aliases():
    deps, repo, _, _ = world(fact_files(pilot=[entry(source_key="a", subject="java")]), names={"coffee": 7}, aliases={"java": 7})
    svc.ingest_fact_files(deps, None)
    assert repo.identity.created == [("java", None)] and ("subject", "java", None, False) in repo.log


def test_a_vault_file_cited_by_many_facts_is_fingerprinted_once():
    note = f"{VAULT}/n.md"
    deps, repo, inputs, _ = world({"general_facts.json": [entry(source_key=f"k-{i}", statement=f"S{i}.", origin_path=note)
                                                           for i in range(4)]})
    svc.ingest_general_facts(deps, None)
    assert fingerprinted(repo) == [note] and {f.origin_file_id for f in repo.facts} == {1}


def test_general_facts_do_not_derive_an_origin_note_from_notes():
    deps, repo, inputs, _ = world({"general_facts.json": [entry(notes=f"{VAULT}/x.md, y")]})
    svc.ingest_general_facts(deps, None)
    assert fingerprinted(repo) == [] and repo.facts[0].origin_file_id is None


def test_a_legacy_entry_gets_unreviewed_freshness_and_its_note_a_current_one_keeps_its_own():
    legacy = {"subject": "s", "statement": "Old.", "trust_level": "low", "date_added": "2026-01-02"}
    deps, repo, _, _ = world(fact_files(pilot=[legacy, entry(source_key="new", captured_via="cli")]))
    svc.ingest_fact_files(deps, None)
    old, new = repo.facts
    assert old.freshness == "unreviewed" and "predates the freshness field" in old.notes
    assert new.freshness == "no-decay" and new.captured_via == "cli"
    assert old.source_key.startswith("legacy-")


def test_the_implicit_revision_carries_the_entry_provenance():
    deps, repo, _, _ = world({"general_facts.json": [entry(captured_via="mcp", session_id="s-1", kind="decision",
                                                           valid_from="2026", applies_to=" adults ")]})
    svc.ingest_general_facts(deps, None)
    (fact_id, rev), = repo.revisions
    assert (fact_id, rev["source_key"], rev["revision"], rev["changed_via"], rev["session_id"], rev["kind"]) == \
        (1, "k-1", 1, "mcp", "s-1", "decision")
    assert (rev["valid_from"], rev["applies_to"], rev["changed_at"]) == ("2026", "adults", "2026-01-02")
    row = repo.facts[0]
    assert (row.kind, row.valid_from, row.applies_to, row.date_added) == ("decision", "2026", "adults", "2026-01-02")


# ------------------------------------------------------------------ sources and keys

def test_a_known_citekey_is_linked_and_an_unknown_one_is_reported_not_linked():
    deps, repo, _, _ = world({"general_facts.json": [
        entry(source_key="a", source_citekey="known", source_locator="p. 3", source_quote="q"),
        entry(source_key="b", statement="B.", source_citekey="ghost"),
    ]}, sources={"known": 7})
    report = svc.ingest_general_facts(deps, None)
    assert repo.links == [(1, 7, "p. 3", "q")]
    assert report.unknown_citekeys == {"ghost"} and [i.source_id for i in report.ingested] == [7, None]


def test_entries_without_their_own_key_count_as_derived():
    bare = {"subject": "s", "statement": "One.", "trust_level": "low", "date_added": "2026-01-02",
            "freshness": "no-decay", "recheck_rationale": "r"}
    deps, _, _, _ = world({"general_facts.json": [bare, dict(bare, statement="Two."), entry(source_key="own")]})
    assert svc.ingest_general_facts(deps, None).derived_keys == 2


def test_load_fact_file_entries_reads_every_file_in_order_with_keys_and_pilot_flag():
    deps, _, _, _ = world(fact_files(pilot=[entry(source_key="p-1")], **{"facts_batch2.json": [entry(source_key="b-1")]}))
    refs = svc.load_fact_file_entries(deps)
    assert [(r.file, r.index, r.key, r.is_pilot) for r in refs] == [("pilot_facts.json", 0, "p-1", True), ("facts_batch2.json", 0, "b-1", False)]


# ------------------------------------------------------------------ the report

def test_the_report_renders_the_lines_the_steps_print():
    deps, _, _, _ = world(fact_files(pilot=[entry(source_key="a", source_citekey="ghost"),
                                            entry(source_key="b", statement="B.", visibility="public")]), raised=[(1, "x")])
    warned = []
    lines = decisions.render(svc.ingest_fact_files(deps, None, warn=warned.append))
    assert len(warned) == 1 and warned[0].startswith("  WARNING -- skipping fact with invalid visibility")   # said when found
    assert lines == [
        "  privacy rules raised 1 fact(s) to private",
        "[facts] inserted 1, skipped 1 (bad shape)",
        "  WARNING -- citekeys referenced but not found in sources: ['ghost']",
        "  facts by freshness: {'no-decay': 1}",
        "  facts by trust_level: {'low': 1}",
        "  facts by is_personal: {0: 1}",
    ]


def test_a_skip_warning_is_emitted_before_a_later_entry_fails_the_build():
    deps, _, _, _ = world(fact_files(pilot=[entry(source_key="a", visibility="public"), entry(source_key="d"),
                                            entry(source_key="d", statement="Again.")]))
    warned = []
    with pytest.raises(ValueError, match="duplicate source_key"):
        svc.ingest_fact_files(deps, None, warn=warned.append)
    assert len(warned) == 1 and "invalid visibility" in warned[0]


def test_the_general_report_has_no_breakdowns():
    deps, _, _, _ = world({"general_facts.json": [entry()]})
    assert decisions.render(svc.ingest_general_facts(deps, None)) == ["[seed_general_facts] inserted 1, skipped 0 (bad shape)"]


# ------------------------------------------------------------------ edge inputs

def test_no_entries_still_loads_the_rules_applies_them_and_commits_once():
    deps, repo, _, _ = world({"general_facts.json": []})
    report = svc.ingest_general_facts(deps, None)
    assert [e[0] for e in repo.log] == ["rules-loaded", "privacy-applied", "commit"]
    assert report.ingested == [] and report.skipped == [] and report.breakdowns == {}


def test_a_blank_statement_is_a_silent_skip_and_a_nul_statement_is_stored_as_given():
    deps, repo, _, _ = world({"general_facts.json": [entry(source_key="a", statement="   "),
                                                      entry(source_key="b", statement="x\x00y")]})
    report = svc.ingest_general_facts(deps, None)
    assert [s.warning for s in report.skipped] == [None]
    assert [f.statement for f in repo.facts] == ["x\x00y"]


def test_a_failure_on_the_second_entry_leaves_the_first_written_and_nothing_committed():
    deps, repo, _, privacy = world({"general_facts.json": [entry(source_key="a", source_citekey="known"),
                                                            entry(source_key="b", statement="B.", date_added=None)]},
                                   sources={"known": 7})
    with pytest.raises(ValueError, match="date_added"):
        svc.ingest_general_facts(deps, None)
    assert [f.source_key for f in repo.facts] == ["a"] and repo.links == [(1, 7, None, None)]
    assert repo.committed == 0 and privacy.applied == []


def test_each_entry_writes_its_fact_then_its_revision_then_its_source_link_in_entry_order():
    deps, repo, _, _ = world({"general_facts.json": [
        entry(source_key="a", source_citekey="known"), entry(source_key="b", statement="B.", source_citekey="known")]},
        sources={"known": 7})
    svc.ingest_general_facts(deps, None)
    assert repo.writes == [("fact", "a"), ("revision", 1), ("link", 1), ("fact", "b"), ("revision", 2), ("link", 2)]


# ------------------------------------------------------------------ one implementation, results read

def _parse(name):
    with open(codebase.path(name), encoding="utf-8") as f:
        return codebase.parse(f.read())


def test_both_steps_run_the_same_decisions_through_one_function(monkeypatch):
    seen = []
    real = svc.ingest_entries
    monkeypatch.setattr(svc, "ingest_entries", lambda deps, con, entries, profile, *a, **k: seen.append(profile.label) or real(deps, con, entries, profile, *a, **k))
    d1, *_ = world(fact_files(pilot=[entry()]))
    d2, *_ = world({"general_facts.json": [entry()]})
    svc.ingest_fact_files(d1, None)
    svc.ingest_general_facts(d2, None)
    assert seen == ["facts", "seed_general_facts"]


@pytest.mark.parametrize("step", ["ingest/facts.py", "ingest/seed_general_facts.py"])
def test_a_step_holds_no_decision_and_no_sql_of_its_own(step):
    tree = _parse(step)
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | \
               {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not imported & {"revisions", "fixity_rules", "privacy", "sqlite3", "ingest.fact_ingest_rules", "ingest.shared"}, imported
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr in ("execute", "executemany", "cursor")]


def test_no_caller_discards_an_ingest_report():
    """A step that called `ingest_fact_files(...)` and dropped the report would print nothing and hide a skipped fact."""
    offenders = []
    for m in codebase.modules():
        if m.folder == "":
            continue
        for node in ast.walk(codebase.parse(open(m.path, encoding="utf-8").read())):
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                f = node.value.func
                called = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                if called in ("ingest_fact_files", "ingest_general_facts", "ingest_entries"):
                    offenders.append(f"{m.rel}:{node.lineno}")
    assert offenders == [], offenders


def test_the_lane_declares_no_fact_repository_of_its_own_and_asks_for_nothing_measurement_related():
    """The foundation's FactRepository is the one contract; the ingest declares only the part it calls, and that
    part has no measurement linking (client logic)."""
    from knowledge.build import build_port
    from knowledge.build import fact_ingest_port
    assert not hasattr(fact_ingest_port, "FactRepository")
    members = {m for m in vars(fact_ingest_port.FactStore) if not m.startswith("_")}
    assert members <= set(vars(build_port.FactRepository)) and "link_measurements" not in members
