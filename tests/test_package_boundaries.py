"""The responsibility packages under `src/knowledge` and what may cross between them.

Two rules. A package imports only the packages listed for it (all of them earlier in the list, so there are no
cycles). And another package may use only a package's public modules; `app`, which composes everything, may use any.
To widen either table is a design decision: change it here, on purpose.
"""
import ast

import codebase
import pytest

# package: (the packages it may import, its modules other packages may use). In dependency order.
PACKAGES = {
    "base": ((), ("build_records", "build_steps_port", "clock_port", "codepaths", "entity_queries_port", "fact_state",
                  "ids_port", "inputs_port", "locations", "locks", "private_edit_store", "private_git_port",
                  "textmatch", "timestamps", "validtime")),
    "privacy": (("base",), ("modes", "privacy", "privacy_floor_service", "privacy_rules_port")),
    "subjects": (("base", "privacy"), ("subject_files_port", "subject_repository_store", "subject_rules",
                                       "subjects_store")),
    "sources": (("base", "privacy", "subjects"), ("acquisition_store", "fixity_rules", "fixity_store", "identifiers",
                                                  "identity_service", "quote_check_rules", "source_repository_store",
                                                  "source_status_store", "sources_port")),
    "entities": (("base", "privacy"), ("entities_store", "entity_files_port", "entity_link_rules",
                                       "entity_repository_store", "entity_rules", "privacy_store")),
    "claims": ((), ("claims_store",)),
    "database": (("base",), ("live_schema_store", "migration_rules", "snapshot_port", "snapshot_service",
                             "snapshot_store")),
    "facts": (("base", "privacy", "subjects", "sources", "entities", "database"),
              ("add_fact_store", "fact_entry", "fact_repository_port", "fact_rules", "new_fact", "revisions",
               "revisions_store")),
    "intake": (("base", "privacy", "facts"), ()),
    "review": (("base", "privacy", "facts"), ("review_rules", "review_store")),
    "build": (("base", "privacy", "subjects", "sources", "entities", "claims", "database", "facts"),
              ("build_files_port", "build_port", "build_rules", "client_registry")),
    "recall": (("base", "privacy", "sources", "entities", "claims", "database", "facts", "review", "build"),
               ("fact_queries", "fact_reads_port", "modes_store")),
    "normaltier": (("privacy", "build"), ()),
    "curation": (("base", "privacy", "subjects", "entities", "database", "facts", "build"), ()),
    "cutover": (("base", "privacy", "subjects", "entities", "database", "facts", "build"), ()),
    "mcp": (("privacy", "sources", "facts", "recall"), ()),
    "inbox": (("facts", "review"), ()),
    "autobuild": (("base",), ()),
    "docgen": (("base",), ()),
}
ORDER = [*PACKAGES, "app"]
# `knowledge/ingest` holds the step scripts and tools, which compose like `app` does; `client` is not the base's.
APP_FOLDERS = ("app", "ingest", "")


def _package_of(module):
    parts = module.path[len(codebase.CODE_ROOT) + 1:].split("/")
    folder = parts[0] if len(parts) > 1 else ""
    return "app" if folder in APP_FOLDERS else folder


def _homes():
    return {m.name: _package_of(m) for m in codebase.modules() if not m.name.startswith("__")}


def crossings(package, source, homes):
    """[(line, imported module, its package)] for each import in `source`, from `package`, of another package."""
    found = []
    for node in ast.walk(codebase.parse(source)):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module, *(a.name for a in node.names)]
        else:
            continue
        for name in names:
            stem = name.split(".")[-1]
            other = homes.get(stem)
            if other not in (None, "client", package):
                found.append((node.lineno, stem, other))
    return found


def problems(package, source, homes):
    if package in ("app", "client"):
        return []
    allowed = PACKAGES[package][0]
    out = []
    for line, stem, other in crossings(package, source, homes):
        if other not in allowed:
            out.append(f"line {line}: {package} may not import {other} ({stem})")
        elif stem not in PACKAGES[other][1]:
            out.append(f"line {line}: {stem} is private to {other}")
    return out


def test_the_table_lists_exactly_the_packages_there_are():
    assert set(codebase.packages()) == set(ORDER)


def test_a_package_imports_only_earlier_packages():
    for i, (package, (allowed, _)) in enumerate(PACKAGES.items()):
        assert set(allowed) <= set(ORDER[:i]), package


def test_no_package_crosses_a_boundary():
    homes = _homes()
    found = [f"{m.name}: {p}" for m in codebase.modules() if not m.name.startswith("__")
             for p in problems(_package_of(m), open(m.path, encoding="utf-8").read(), homes)]
    assert found == []


def test_every_public_module_is_in_its_package_and_used_from_outside():
    """A public list only shrinks by itself: an entry nobody outside the package uses any more is removed."""
    homes = _homes()
    used = {stem for m in codebase.modules() if not m.name.startswith("__") and _package_of(m) not in ("app", "client")
            for _, stem, _ in crossings(_package_of(m), open(m.path, encoding="utf-8").read(), homes)}
    for package, (_, public) in PACKAGES.items():
        assert {homes.get(n) for n in public} <= {package}, package
        assert set(public) <= used, (package, sorted(set(public) - used))


@pytest.mark.parametrize("package, code, message", [
    ("privacy", "from knowledge.facts import revisions", "may not import facts"),
    ("privacy", "def f():\n    import knowledge.app.container", "may not import app"),
    ("privacy", "from knowledge.base.locks import FileLock\nfrom knowledge.base import script_runner", "private to base"),
    ("intake", "from knowledge.facts.fact_repository_store import X", "private to facts"),
])
def test_a_crossing_is_reported(package, code, message):
    assert any(message in p for p in problems(package, code, _homes()))


def test_a_public_import_and_the_composition_root_are_allowed():
    homes = _homes()
    assert problems("privacy", "from knowledge.base import locks", homes) == []
    assert problems("app", "from knowledge.facts import fact_repository_store", homes) == []
