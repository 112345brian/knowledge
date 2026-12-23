"""Architecture enforcement (#36): tach module boundaries + import-linter contracts, run as tests.

Positive tests run both tools on the real tree. Negative tests prove every rule can fail: each
copies the real config (with the `#planned:` entries switched on, so the planned layout is
exercised too) into a temp dir holding an EMPTY module per configured module, adds one offending
import, and asserts the tool reports it. Real modules are never touched.

See README "Architecture enforcement" and tests/arch_check.py (why import-linter needs the
generated `kn` shadow package).
"""
import codebase
import os
import re
import sys
import tomllib

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import arch_check as ac  # noqa: E402

REPO = ac.REPO
TACH_TOML = os.path.join(REPO, "tach.toml")
PYPROJECT = os.path.join(REPO, "pyproject.toml")
CODE = os.path.join(REPO, ac.CODE)   # the package folder: what the scans and stems are over


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


PACKAGES = (*codebase.packages(), "ingest", "client")   # every folder of the code: responsibilities, ETL, client sources
TACH_PACKAGES = (*codebase.packages(), "ingest")       # the ones tach governs: client/ is the client's own and is excluded from tach.toml


def _bare(name):
    """`knowledge.build.shared` / `knowledge.privacy.privacy` -> `shared` / `privacy`: tach names a module by its dotted path,
    the import-linter shadow, the architecture map and the tests use the bare module name (unique across the repo)."""
    name = codebase.bare(name).removeprefix("knowledge.")
    for package in PACKAGES:
        if name.startswith(package + "."):
            return name[len(package) + 1:]
    return name


def _tach_modules(text):
    return {_bare(m["path"]): m for m in tomllib.loads(text)["modules"]}


def _il_contracts(text):
    return {c["id"]: c for c in tomllib.loads(text)["tool"]["importlinter"]["contracts"]}


# --------------------------------------------------------------------- the real tree


def test_tach_check_passes():
    rc, out = ac.run_tach(REPO)
    assert rc == 0, "tach check failed (uv run tach check):\n" + out


def test_every_imported_third_party_package_is_declared():
    rc, out = ac.run_tach_external(REPO)
    assert rc == 0, "an imported package is not declared in pyproject.toml (uv run tach check-external):\n" + out


def test_import_linter_passes():
    rc, out = ac.run_import_linter(CODE, PYPROJECT)
    assert rc == 0, "import-linter contracts broken (uv run python tests/arch_check.py):\n" + out


def test_git_only_runs_inside_private_git():
    problems = ac.scan_git_usage(CODE)
    assert problems == [], "git must only be run by private_git.py:\n" + "\n".join(problems)


MODEL = {"fact_rules", "timestamps", "validtime", "textmatch", "identifiers", "source_status", "entity_rules", "fact_state", "fact_entry", "locations", "pipeline_context", "fixity_rules", "acquisition_rules", "source_record", "subject_rules"}  # the innermost ring: imports nothing else
PIPELINE_RULES = {"measurement_rules", "source_ingest_rules",
                  "backfill_rules", "artist_rules", "music_ingest_rules"}  # pure, but only the pipeline (or one client) uses them
BUILD_TOOLING = {"normal_db", "leak_test"}  # the normal-db and leak-test entry points: pipeline adapters
ONION_LAYERS = ("composition", "infrastructure", "application", "domain_services", "model")  # the library side of tach.toml, outermost first


def _in_tree(package):
    """A package folder, relative to a checkout."""
    return os.path.join("src", "knowledge_client") if package == "client" else os.path.join(ac.CODE, package)


def _folder(package):
    return codebase.CLIENT_ROOT if package == "client" else os.path.join(CODE, package)


def _package_modules():
    return {p: {f[:-3] for f in os.listdir(_folder(p)) if f.endswith(".py") and f != "__init__.py"} for p in PACKAGES}


def test_packages_hold_only_modules_tach_knows_under_their_package_name():
    """ingest/ (the core ETL) and client/ (optional sources) are packages. Each module is classified in tach.toml as
    `<package>.<name>`, and a bare name exists in only one place (the import-linter shadow is flat)."""
    raw = {m["path"] for m in tomllib.loads(_read(TACH_TOML))["modules"]}
    seen = {f[:-3] for f in os.listdir(CODE) if f.endswith(".py") and not f.startswith("__")}
    for package, names in _package_modules().items():
        assert names, package
        if package not in TACH_PACKAGES:
            assert not any(m.startswith(f"knowledge.{package}.") for m in raw), f"tach.toml lists {package}/ modules; it excludes them"
            assert not seen & names, f"a module exists in both the repo root and {package}/: {sorted(seen & names)}"
            seen |= names
            continue
        assert {f"knowledge.{package}.{n}" for n in names} <= raw, sorted(n for n in names if f"knowledge.{package}.{n}" not in raw)
        assert not seen & names, f"a module exists in both the repo root and {package}/: {sorted(seen & names)}"
        seen |= names


def test_nothing_in_ingest_imports_the_client_package():
    """The core builds a complete knowledge.db without any client source: it must not depend on one."""
    import ast
    for name in _package_modules()["ingest"]:
        tree = codebase.parse(_read(os.path.join(CODE, "ingest", name + ".py")))
        for node in ast.walk(tree):
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not any(m == "client" or m.startswith("client.") for m in mods), f"ingest/{name}.py imports {mods}"


CLIENT_LAYERS = ("pipeline", "composition", "infrastructure", "application", "domain_services", "model")


def _client_layer(stem):
    if stem == "bootstrap" or stem.endswith("_ingest"):
        return "composition"
    if stem.endswith("_store"):
        return "infrastructure"
    if stem.endswith("_service"):
        return "application"
    if stem.endswith(("_port", "_records", "_rules")) or stem == "artist_directory":
        return "domain_services"
    return "pipeline"


def _client_ring_violations(source, source_layer, known_layers):
    import ast
    tree = codebase.parse(source)
    source_rank = CLIENT_LAYERS.index(source_layer)
    problems = []
    for node in ast.walk(tree):
        imported = []
        if isinstance(node, ast.Import):
            imported = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imported = ([f"client.{a.name}" for a in node.names] if node.module == "client" else [node.module])
        for name in imported:
            root = name.split(".")[0]
            target = "pipeline" if root == "ingest" else known_layers.get(root)
            if root == "client" and len(name.split(".")) > 1:
                target = _client_layer(name.split(".")[1])
            if target is not None and CLIENT_LAYERS.index(target) < source_rank:
                problems.append(f"imports outward to {name} ({target})")
            elif root == "sqlite3" and source_rank > CLIENT_LAYERS.index("infrastructure"):
                problems.append(f"imports sqlite3 from {source_layer}")
    return problems


def test_client_ring_rules_are_derived_without_a_client_config():
    tach = _tach_modules(_read(TACH_TOML))
    known = {name.split(".", 1)[-1]: row["layer"] for name, row in tach.items()}
    problems = []
    for stem in sorted(ac.client_stems(CODE)):
        path = os.path.join(codebase.CLIENT_ROOT, stem + ".py")
        problems.extend(f"client/{stem}.py: {problem}" for problem in
                        _client_ring_violations(_read(path), _client_layer(stem), known))
    assert problems == [], "client ring violations:\n" + "\n".join(problems)


def test_client_ring_rules_flag_outward_imports_without_registration():
    assert _client_ring_violations("import sqlite3", "application", {})
    assert _client_ring_violations("from knowledge_client import foo_store", "application", {})
    assert _client_ring_violations("import json", "application", {}) == []


def test_every_module_is_classified_in_both_configs():
    """A new top-level module must pick a layer in tach.toml AND appear in the import-linter
    contracts (tach's root_module=forbid catches the first; this catches the second)."""
    contracts = _il_contracts(_read(PYPROJECT))
    up = contracts["libraries-never-import-upward"]
    classified = {m.split(".", 1)[1] for m in up["source_modules"] + up["forbidden_modules"]}
    client = set(ac.client_stems(CODE))
    importable = set(ac.importable_stems(CODE)) - client       # client/ is the client's own: nothing there must be listed
    assert importable == classified - client, (
        f"modules missing from import-linter contracts: {sorted(importable - classified)}; "
        f"stale entries: {sorted(classified - client - importable)}")
    assert classified & client <= set(ac.importable_stems(CODE))
    tach = _tach_modules(_read(TACH_TOML))
    assert importable <= set(tach), f"modules missing from tach.toml: {sorted(importable - set(tach))}"


@pytest.mark.parametrize("enable", [False, True], ids=["live", "with-planned"])
def test_configs_agree_on_what_a_library_is(enable):
    """The library list is written in three places (every tach layer below `pipeline`: composition, infrastructure,
    application, domain_services and model; and the two import-linter contracts); they must not drift apart."""
    t, p = _read(TACH_TOML), _read(PYPROJECT)
    if enable:
        t, p = ac.enable_planned(t), ac.enable_planned(p)
    tach_libs = {n for n, m in _tach_modules(t).items() if m["layer"] in ONION_LAYERS or n in PIPELINE_RULES or n in BUILD_TOOLING}
    c = _il_contracts(p)
    client = set(ac.client_stems(CODE))      # listed in the contracts for the shipped sources, not in tach.toml
    up = {m.split(".", 1)[1] for m in c["libraries-never-import-upward"]["source_modules"]} - client
    assert up == tach_libs
    ty = {m.split(".", 1)[1] for m in c["typer-only-in-knowledge"]["source_modules"]} - client
    serving = {n for n, m in _tach_modules(t).items() if m["layer"] == "serving"}
    assert ty == tach_libs | serving | {"cli_parity"}
    assert "libraries-layered" not in c, "ring order has one source of truth: tach.toml's `layers`"


def test_planned_entries_are_uncommented_once_the_module_exists():
    """Every `#planned:` line that mentions a not-yet-existing module must be activated when that
    module's file lands, so merging a module cannot silently skip its layer and import rules."""
    planned = {name for _, name in ac.planned_modules(_read(TACH_TOML))}
    landed = sorted(n for n in planned if n in ac.top_level_stems(CODE))
    stale = []
    for path in (TACH_TOML, PYPROJECT):
        for lineno, line in enumerate(_read(path).splitlines(), 1):
            if line.startswith(ac.PLANNED_PREFIX):
                for name in landed:
                    if re.search(r'"(?:kn\.)?' + name + r'"', line) or f'path = "{name}"' in line:
                        stale.append(f"{os.path.basename(path)}:{lineno}: {name}")
    assert not stale, (
        "module file now exists: delete the '#planned: ' prefix on these lines and set depends_on / "
        "layer to its real imports:\n" + "\n".join(stale))


# --------------------------------------------------------------------- negative tests


# The documented subprocess exceptions must exist in the tree or import-linter reports the
# ignore_imports line as unmatched (a stale exception is an error, as it should be).
BASELINE_CODE = {
    "private_git": "import subprocess\n",
    "script_runner": "import subprocess\n",
    "acquisition_store": "import subprocess\n",   # #46: the read-only macOS `xattr` reader
    "autobuild_store": "import subprocess\n",     # launchctl, on `autobuild --install` only
    # THE one CLI -> serving exception (launcher), exactly as written in the real cli_inbox.py.
    "cli_inbox": "from knowledge.inbox import inbox  # tach-ignore knowledge.inbox.inbox\n",
}


@pytest.fixture
def tree(tmp_path):
    """Synthetic project: real configs with planned entries ON, one empty file per tach module."""
    d = tmp_path / "proj"
    d.mkdir()
    tach_text = ac.enable_planned(_read(TACH_TOML))
    (d / "tach.toml").write_text(tach_text)
    (d / "pyproject.toml").write_text(ac.enable_planned(_read(PYPROJECT)))
    # Baseline = the maximal legal graph: every module imports exactly what tach.toml lets it
    # import (tach `exact = true` also rejects declared-but-unused dependencies), plus the
    # documented subprocess exceptions.
    for folder in (ac.CODE, *(_in_tree(p) for p in PACKAGES)):
        (d / folder).mkdir(parents=True)
        (d / folder / "__init__.py").write_text("")
    for name, mod in _tach_modules(tach_text).items():
        lines = [f"import {dep}" for dep in mod["depends_on"]]
        lines.append(BASELINE_CODE.get(name, ""))
        _module_path(d, name).write_text("\n".join(lines) + "\n")
    # client/ is not in tach.toml, but the import-linter contracts name the shipped client modules: an empty stub each
    for stem in ac.client_stems(CODE):
        stub = d / "src" / "knowledge_client" / f"{stem}.py"
        if not stub.exists():
            stub.write_text("")
    return d


def _check(tree, tool):
    if tool == "tach":
        return ac.run_tach(str(tree))
    return ac.run_import_linter(str(tree / ac.CODE), str(tree / "pyproject.toml"))


_MODULE_DIR = {name: package for package, names in _package_modules().items() for name in names}


def _module_path(tree, module):
    """Where a synthetic module lives: in its package directory, or the root."""
    package = _MODULE_DIR.get(module)
    return tree / (_in_tree(package) if package else ac.CODE) / f"{module}.py"


def _offend(tree, module, code):
    p = _module_path(tree, module)
    p.write_text((p.read_text() if p.exists() else "") + code + "\n")


def test_baseline_full_config_passes_on_empty_tree(tree):
    """Planned entries enabled + an empty file per module: both tools pass. If this fails the
    planned lines themselves are malformed, and the negative tests below prove nothing."""
    for tool in ("tach", "import-linter"):
        rc, out = _check(tree, tool)
        assert rc == 0, f"{tool}:\n{out}"


# (id, module that gets the offending code, code, [(tool, [substrings expected in its output])])
CASES = [
    ("lib-imports-cli", "privacy", "from knowledge.app import cli_main",
     [("tach", ["privacy", "cli_main"]), ("import-linter", ["kn.privacy", "kn.cli_main", "BROKEN"])]),
    ("lib-lazy-imports-cli", "privacy", "def f():\n    import knowledge.app.cli_main",
     [("tach", ["privacy", "cli_main"]), ("import-linter", ["kn.privacy", "kn.cli_main", "BROKEN"])]),
    ("lib-imports-cli-registry", "clock", "from knowledge.app.cli_parity import X",
     [("tach", ["clock", "cli_parity"]), ("import-linter", ["kn.clock", "kn.cli_parity"])]),
    ("lib-imports-serving", "modes", "from knowledge.inbox import inbox",
     [("tach", ["modes", "inbox"]), ("import-linter", ["kn.modes", "kn.inbox"])]),
    ("lib-imports-pipeline", "modes", "from knowledge.app import build",
     [("tach", ["modes", "build"]), ("import-linter", ["kn.modes", "kn.build"])]),
    ("lib-imports-typer", "clock", "import typer",
     [("import-linter", ["never import typer", "kn.clock", "typer", "BROKEN"])]),
    ("lib-imports-typer-lazy", "review", "def f():\n    import typer",
     [("import-linter", ["kn.review", "typer"])]),
    ("lib-imports-click", "paths", "from click import echo",
     [("import-linter", ["kn.paths", "click"])]),
    ("registry-imports-typer", "cli_parity", "import typer",
     [("import-linter", ["kn.cli_parity", "typer"])]),
    ("cli-imports-serving", "cli_main", "from knowledge.inbox import inbox",
     [("tach", ["cli_main", "inbox"]), ("import-linter", ["never imports the serving layers", "kn.inbox"])]),
    ("cli-module-imports-serving", "cli_lifecycle", "from knowledge.app import mcp_server",
     [("tach", ["cli_lifecycle", "mcp_server"]), ("import-linter", ["kn.cli_lifecycle", "kn.mcp_server"])]),
    ("serving-imports-pipeline", "inbox", "from knowledge.app import build",
     [("tach", ["inbox", "build"]), ("import-linter", ["never imports the pipeline", "kn.build"])]),
    ("serving-imports-claims-audit", "inbox", "from knowledge.claims import claims_audit",
     [("tach", ["inbox", "claims_audit"]), ("import-linter", ["only through modes", "kn.claims_audit"])]),
    ("serving-imports-knowledge-queries", "mcp_server", "from knowledge.app.cli_main import cmd_search",
     [("tach", ["mcp_server", "cli_main"]), ("import-linter", ["only through modes", "kn.cli_main"])]),
    ("serving-uses-raw-sqlite", "inbox", "import sqlite3",
     [("import-linter", ["only through modes", "sqlite3"])]),
    ("serving-imports-revisions", "mcp_server", "from knowledge.facts import revisions",
     [("tach", ["mcp_server", "revisions"]), ("import-linter", ["kn.mcp_server", "kn.revisions"])]),
    # ---- the inbox (real module, #36): it may import review and lifecycle and the stdlib, nothing else
    ("inbox-imports-revisions", "inbox", "from knowledge.facts import revisions",
     [("tach", ["inbox", "revisions"]), ("import-linter", ["only through modes", "kn.inbox", "kn.revisions"])]),
    ("inbox-imports-revisions-lazily", "inbox", "def f():\n    from knowledge.facts import revisions",
     [("tach", ["inbox", "revisions"]), ("import-linter", ["kn.inbox", "kn.revisions"])]),
    ("inbox-from-imports-revisions", "inbox", "from knowledge.facts.revisions import parse_timestamp",
     [("tach", ["inbox", "revisions"]), ("import-linter", ["kn.inbox", "kn.revisions"])]),
    ("inbox-imports-privacy", "inbox", "from knowledge.privacy import privacy",
     [("tach", ["inbox", "privacy"]), ("import-linter", ["only through modes", "kn.inbox", "kn.privacy"])]),
    ("inbox-imports-the-git-helper", "inbox", "from knowledge.base.private_git import commit_private_change",
     [("tach", ["inbox", "private_git"]), ("import-linter", ["only through modes", "kn.inbox", "kn.private_git"])]),
    ("inbox-imports-add-fact", "inbox", "from knowledge.app import add_fact",
     [("tach", ["inbox", "add_fact"]), ("import-linter", ["kn.inbox", "kn.add_fact"])]),
    ("inbox-imports-facts-batch", "inbox", "from knowledge.app import facts_batch",
     [("tach", ["inbox", "facts_batch"]), ("import-linter", ["kn.inbox", "kn.facts_batch"])]),
    ("inbox-imports-migrate-memory", "inbox", "from knowledge.app import migrate_memory",
     [("tach", ["inbox", "migrate_memory"]), ("import-linter", ["kn.inbox", "kn.migrate_memory"])]),
    ("inbox-imports-normal-db", "inbox", "from knowledge.app import normal_db",
     [("tach", ["inbox", "normal_db"]), ("import-linter", ["kn.inbox", "kn.normal_db"])]),
    ("inbox-lazy-sqlite", "inbox", "def f():\n    import sqlite3",
     [("import-linter", ["only through modes", "kn.inbox", "sqlite3"])]),
    ("inbox-imports-typer", "inbox", "import typer",
     [("import-linter", ["never import typer", "kn.inbox", "typer"])]),
    ("inbox-imports-the-cli-app", "inbox", "from knowledge.app import cli_main as knowledge",
     [("tach", ["inbox", "cli_main"]), ("import-linter", ["kn.inbox", "kn.cli_main"])]),
    ("inbox-imports-a-cli-module", "inbox", "from knowledge.app import cli_lifecycle",
     [("tach", ["inbox", "cli_lifecycle"])]),
    ("inbox-imports-cli-inbox", "inbox", "from knowledge.app import cli_inbox",
     [("tach", ["inbox", "cli_inbox"])]),
    # ---- the CLI -> serving exception is exactly the one launcher edge
    ("cli-lifecycle-imports-inbox", "cli_lifecycle", "from knowledge.inbox import inbox",
     [("tach", ["cli_lifecycle", "inbox"]), ("import-linter", ["never imports the serving layers", "kn.cli_lifecycle", "kn.inbox"])]),
    ("cli-migrate-imports-inbox", "cli_migrate", "from knowledge.inbox import inbox",
     [("tach", ["cli_migrate", "inbox"]), ("import-linter", ["kn.cli_migrate", "kn.inbox"])]),
    ("cli-facts-batch-imports-inbox-lazily", "cli_facts_batch", "def f():\n    from knowledge.inbox import inbox",
     [("tach", ["cli_facts_batch", "inbox"]), ("import-linter", ["kn.cli_facts_batch", "kn.inbox"])]),
    ("cli-parity-imports-inbox", "cli_parity", "from knowledge.inbox import inbox",
     [("tach", ["cli_parity", "inbox"]), ("import-linter", ["kn.cli_parity", "kn.inbox"])]),
    ("cli-inbox-imports-mcp-server", "cli_inbox", "from knowledge.app import mcp_server",
     [("tach", ["cli_inbox", "mcp_server"]), ("import-linter", ["kn.cli_inbox", "kn.mcp_server"])]),
    ("cli-inbox-imports-the-pipeline", "cli_inbox", "from knowledge.app import build",
     [("tach", ["cli_inbox", "build"])]),
    ("cli-inbox-imports-unlisted-library", "cli_inbox", "from knowledge.facts import revisions",
     [("tach", ["cli_inbox", "revisions"])]),
    # ---- libraries never import the new CLI / serving modules or each other upward
    ("lib-imports-cli-lifecycle", "review", "from knowledge.app import cli_lifecycle",
     [("tach", ["review", "cli_lifecycle"]), ("import-linter", ["kn.review", "kn.cli_lifecycle", "BROKEN"])]),
    ("lib-imports-cli-migrate", "migrate_memory", "from knowledge.app import cli_migrate",
     [("tach", ["migrate_memory", "cli_migrate"]), ("import-linter", ["kn.migrate_memory", "kn.cli_migrate"])]),
    ("lib-imports-cli-facts-batch", "facts_batch", "from knowledge.app import cli_facts_batch",
     [("tach", ["facts_batch", "cli_facts_batch"]), ("import-linter", ["kn.facts_batch", "kn.cli_facts_batch"])]),
    ("lib-imports-cli-inbox", "lifecycle", "def f():\n    from knowledge.app import cli_inbox",
     [("tach", ["lifecycle", "cli_inbox"]), ("import-linter", ["kn.lifecycle", "kn.cli_inbox"])]),
    ("lifecycle-imports-inbox", "lifecycle", "from knowledge.inbox import inbox",
     [("tach", ["lifecycle", "inbox"]), ("import-linter", ["kn.lifecycle", "kn.inbox"])]),
    ("lifecycle-imports-pipeline", "lifecycle", "from knowledge.app import build",
     [("tach", ["lifecycle", "build"]), ("import-linter", ["kn.lifecycle", "kn.build"])]),
    ("lifecycle-imports-typer", "lifecycle", "import typer",
     [("import-linter", ["kn.lifecycle", "typer"])]),
    ("lifecycle-subprocess", "lifecycle", "import subprocess",
     [("import-linter", ["kn.lifecycle", "subprocess"])]),
    ("lifecycle-imports-paths", "lifecycle", "from knowledge.base import paths",
     [("tach", ["lifecycle", "paths"])]),
    ("review-imports-lifecycle-cycle", "review", "from knowledge.app import lifecycle",
     [("tach", ["review", "lifecycle"])]),
    ("revisions-imports-lifecycle", "revisions", "from knowledge.app import lifecycle",
     [("tach", ["revisions", "lifecycle"]), ("import-linter", ["kn.revisions", "kn.lifecycle"])]),
    ("lifecycle-imports-facts-batch-sibling", "lifecycle", "from knowledge.app import facts_batch",
     [("tach", ["lifecycle", "facts_batch"])]),
    ("facts-batch-imports-lifecycle-sibling", "facts_batch", "from knowledge.app import lifecycle",
     [("tach", ["facts_batch", "lifecycle"])]),
    ("migrate-memory-imports-facts-batch-sibling", "migrate_memory", "from knowledge.app import facts_batch",
     [("tach", ["migrate_memory", "facts_batch"])]),
    ("modes-imports-lifecycle", "modes", "from knowledge.app import lifecycle",
     [("tach", ["modes", "lifecycle"]), ("import-linter", ["kn.modes", "kn.lifecycle"])]),
    ("facts-batch-imports-revisions-unlisted", "facts_batch", "from knowledge.facts import revisions",
     [("tach", ["facts_batch", "revisions"])]),
    ("migrate-memory-imports-privacy-unlisted", "migrate_memory", "from knowledge.privacy import privacy",
     [("tach", ["migrate_memory", "privacy"])]),
    # ---- cli_* modules stay inside their allowlists
    ("cli-lifecycle-imports-revisions", "cli_lifecycle", "from knowledge.facts import revisions",
     [("tach", ["cli_lifecycle", "revisions"])]),
    ("cli-migrate-imports-lifecycle", "cli_migrate", "from knowledge.app import lifecycle",
     [("tach", ["cli_migrate", "lifecycle"])]),
    ("pipeline-imports-lifecycle", "build", "from knowledge.app import lifecycle",
     [("tach", ["build", "lifecycle"])]),
    ("ingest-step-imports-inbox", "facts", "from knowledge.inbox import inbox",
     [("tach", ["facts", "inbox"])]),
    ("paths-from-non-allowlisted-lib", "modes", "from knowledge.base import paths",
     [("tach", ["modes", "paths"])]),
    ("paths-lazy-from-import", "claims_audit", "def f():\n    from knowledge.base.paths import PRIVATE_DATA_DIR",
     [("tach", ["claims_audit", "paths"])]),
    ("paths-from-serving", "inbox", "from knowledge.base import paths",
     [("tach", ["inbox", "paths"])]),
    ("paths-from-script-not-allowlisted", "seed_artist_members", "from knowledge.base import paths",
     [("tach", ["seed_artist_members", "paths"])]),
    ("private-git-from-non-allowlisted-module", "claims_audit", "from knowledge.base import private_git",
     [("tach", ["claims_audit", "private_git"])]),
    ("subprocess-in-library", "review", "import subprocess",
     [("import-linter", ["import subprocess", "kn.review", "subprocess"])]),
    ("subprocess-in-serving", "inbox", "import subprocess",
     [("import-linter", ["kn.inbox", "subprocess"])]),
    ("subprocess-lazy-in-pipeline", "build", "def f():\n    import subprocess",
     [("import-linter", ["kn.build", "subprocess"])]),
    ("library-cycle-via-upward-import", "revisions", "from knowledge.app import review",
     [("tach", ["revisions", "review"])]),
    ("library-cycle-lazy", "private_git", "def f():\n    from knowledge.app import add_fact",
     [("tach", ["private_git", "add_fact"])]),
    ("independent-siblings-import-each-other", "clock", "from knowledge.base import paths",
     [("tach", ["clock", "paths"])]),
    ("lib-typechecking-import-of-cli", "modes", "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from knowledge.app import cli_main",
     [("import-linter", ["kn.modes", "kn.cli_main"])]),
    ("ingest-step-imports-cli", "seed_sources", "from knowledge.app import cli_main as knowledge",
     [("tach", ["seed_sources", "cli_main"])]),
    ("ingest-step-imports-unlisted-library", "measurements", "from knowledge.app import add_fact",
     [("tach", ["measurements", "add_fact"])]),
    # ---- onion: the domain (privacy) never touches infrastructure or its own adapter
    ("domain-imports-sqlite", "privacy", "import sqlite3",
     [("import-linter", ["never touch the file system", "kn.privacy", "sqlite3", "BROKEN"])]),
    ("domain-lazy-imports-os", "privacy", "def f():\n    import os",
     [("import-linter", ["kn.privacy", "os"])]),
    ("domain-imports-pathlib", "privacy", "from pathlib import Path",
     [("import-linter", ["kn.privacy", "pathlib"])]),
    ("domain-imports-subprocess", "privacy", "import subprocess",
     [("import-linter", ["kn.privacy", "subprocess"])]),
    ("domain-imports-its-adapter", "privacy", "from knowledge.entities import privacy_store",
     [("tach", ["privacy", "privacy_store"]), ("import-linter", ["kn.privacy", "kn.privacy_store"])]),
    ("domain-imports-clock", "privacy", "from knowledge.base import clock",
     [("tach", ["privacy", "clock"]), ("import-linter", ["kn.privacy", "kn.clock"])]),
    ("domain-modes-imports-sqlite", "modes", "import sqlite3",
     [("import-linter", ["never touch the file system", "kn.modes", "sqlite3"])]),
    ("domain-modes-imports-its-adapter", "modes", "from knowledge.recall import modes_store",
     [("tach", ["modes", "modes_store"]), ("import-linter", ["kn.modes", "kn.modes_store"])]),
    ("model-imports-domain-service", "timestamps", "from knowledge.privacy import privacy",
     [("tach", ["timestamps", "privacy"]), ("import-linter", ["kn.timestamps", "kn.privacy"])]),
    ("model-imports-application-service", "fact_rules", "from knowledge.intake import add_fact_service",
     [("tach", ["fact_rules", "add_fact_service"]), ("import-linter", ["kn.fact_rules", "kn.add_fact_service"])]),
    ("domain-modes-imports-revisions", "modes", "from knowledge.facts import revisions",
     [("tach", ["modes", "revisions"])]),   # revisions is a domain module now: only the tach allowlist stops it
    ("domain-claims-audit-imports-clock", "claims_audit", "from knowledge.base import clock",
     [("tach", ["claims_audit", "clock"]), ("import-linter", ["kn.claims_audit", "kn.clock"])]),
    ("domain-claims-audit-imports-sqlite", "claims_audit", "import sqlite3",
     [("import-linter", ["kn.claims_audit", "sqlite3"])]),
    ("domain-timestamps-imports-os", "timestamps", "import os",
     [("import-linter", ["kn.timestamps", "os"])]),
    ("adapter-modes-store-imports-upward", "modes_store", "from knowledge.app import lifecycle",
     [("tach", ["modes_store", "lifecycle"])]),
    ("serving-imports-claims-store", "inbox", "from knowledge.claims import claims_store",
     [("tach", ["inbox", "claims_store"]), ("import-linter", ["only through modes", "kn.claims_store"])]),
    ("domain-revisions-imports-sqlite", "revisions", "import sqlite3",
     [("import-linter", ["never touch the file system", "kn.revisions", "sqlite3"])]),
    ("domain-revisions-imports-os", "revisions", "def f():\n    import os",
     [("import-linter", ["kn.revisions", "os"])]),
    ("domain-revisions-imports-add-fact", "revisions", "from knowledge.app import add_fact",
     [("tach", ["revisions", "add_fact"]), ("import-linter", ["kn.revisions", "kn.add_fact"])]),
    ("domain-revisions-imports-clock", "revisions", "from knowledge.base import clock",
     [("tach", ["revisions", "clock"]), ("import-linter", ["kn.revisions", "kn.clock"])]),
    ("domain-revisions-imports-its-adapter", "revisions", "from knowledge.facts import revisions_store",
     [("tach", ["revisions", "revisions_store"]), ("import-linter", ["kn.revisions", "kn.revisions_store"])]),
    ("domain-review-rules-imports-review-store", "review_rules", "from knowledge.review import review_store",
     [("tach", ["review_rules", "review_store"]), ("import-linter", ["kn.review_rules", "kn.review_store"])]),
    ("domain-review-rules-imports-subprocess", "review_rules", "import subprocess",
     [("import-linter", ["kn.review_rules", "subprocess"])]),
    ("domain-fact-rules-imports-sqlite", "fact_rules", "import sqlite3",
     [("import-linter", ["kn.fact_rules", "sqlite3"])]),
    ("adapter-revisions-store-imports-review", "revisions_store", "from knowledge.app import review",
     [("tach", ["revisions_store", "review"])]),
    ("serving-imports-revisions-store", "inbox", "from knowledge.facts import revisions_store",
     [("tach", ["inbox", "revisions_store"]), ("import-linter", ["only through modes", "kn.revisions_store"])]),
    ("serving-imports-review-store", "inbox", "from knowledge.review import review_store",
     [("tach", ["inbox", "review_store"]), ("import-linter", ["only through modes", "kn.review_store"])]),
    ("domain-new-fact-imports-sqlite", "new_fact", "import sqlite3",
     [("import-linter", ["never touch the file system", "kn.new_fact", "sqlite3"])]),
    ("domain-new-fact-imports-clock", "new_fact", "from knowledge.base import clock",
     [("tach", ["new_fact", "clock"]), ("import-linter", ["kn.new_fact", "kn.clock"])]),
    ("domain-new-fact-imports-uuid", "new_fact", "import uuid",
     [("import-linter", ["kn.new_fact", "uuid"])]),
    ("domain-new-fact-imports-its-adapter", "new_fact", "from knowledge.facts import add_fact_store",
     [("tach", ["new_fact", "add_fact_store"]), ("import-linter", ["kn.new_fact", "kn.add_fact_store"])]),
    ("domain-lifecycle-rules-imports-sqlite", "lifecycle_rules", "import sqlite3",
     [("import-linter", ["kn.lifecycle_rules", "sqlite3"])]),
    ("domain-lifecycle-rules-imports-use-case", "lifecycle_rules", "from knowledge.app import lifecycle",
     [("tach", ["lifecycle_rules", "lifecycle"]), ("import-linter", ["kn.lifecycle_rules", "kn.lifecycle"])]),
    ("domain-lifecycle-rules-imports-review", "lifecycle_rules", "from knowledge.app import review",
     [("tach", ["lifecycle_rules", "review"]), ("import-linter", ["kn.lifecycle_rules", "kn.review"])]),
    ("adapter-add-fact-store-imports-upward", "add_fact_store", "from knowledge.app import add_fact",
     [("tach", ["add_fact_store", "add_fact"])]),
    ("serving-imports-add-fact-store", "inbox", "from knowledge.facts import add_fact_store",
     [("tach", ["inbox", "add_fact_store"]), ("import-linter", ["only through modes", "kn.add_fact_store"])]),
    ("domain-facts-batch-rules-imports-sqlite", "facts_batch_rules", "import sqlite3",
     [("import-linter", ["never touch the file system", "kn.facts_batch_rules", "sqlite3"])]),
    ("domain-facts-batch-rules-imports-use-case", "facts_batch_rules", "from knowledge.app import facts_batch",
     [("tach", ["facts_batch_rules", "facts_batch"]), ("import-linter", ["kn.facts_batch_rules", "kn.facts_batch"])]),
    ("domain-migrate-memory-rules-imports-os", "migrate_memory_rules", "import os",
     [("import-linter", ["kn.migrate_memory_rules", "os"])]),
    ("domain-migrate-memory-rules-imports-clock", "migrate_memory_rules", "from knowledge.base import clock",
     [("tach", ["migrate_memory_rules", "clock"]), ("import-linter", ["kn.migrate_memory_rules", "kn.clock"])]),
    ("domain-migrate-memory-rules-imports-glob", "migrate_memory_rules", "import glob",
     [("import-linter", ["kn.migrate_memory_rules", "glob"])]),
    ("adapter-migrate-memory-store-imports-use-case", "migrate_memory_store", "from knowledge.app import migrate_memory",
     [("tach", ["migrate_memory_store", "migrate_memory"])]),
    ("domain-normal-rules-imports-sqlite", "normal_rules", "import sqlite3",
     [("import-linter", ["never touch the file system", "kn.normal_rules", "sqlite3"])]),
    ("domain-normal-rules-imports-tempfile", "normal_rules", "import tempfile",
     [("import-linter", ["kn.normal_rules", "tempfile"])]),
    ("domain-normal-rules-imports-adapter", "normal_rules", "from knowledge.app import normal_db",
     [("tach", ["normal_rules", "normal_db"]), ("import-linter", ["kn.normal_rules", "kn.normal_db"])]),
    ("domain-leak-rules-imports-sqlite", "leak_rules", "import sqlite3",
     [("import-linter", ["kn.leak_rules", "sqlite3"])]),
    ("domain-leak-rules-imports-leak-test", "leak_rules", "from knowledge.app import leak_test",
     [("tach", ["leak_rules", "leak_test"]), ("import-linter", ["kn.leak_rules", "kn.leak_test"])]),
    ("serving-imports-migrate-memory-store", "inbox", "from knowledge.intake import migrate_memory_store",
     [("tach", ["inbox", "migrate_memory_store"]), ("import-linter", ["only through modes", "kn.migrate_memory_store"])]),
    ("service-imports-adapter", "review_service", "from knowledge.facts import revisions_store",
     [("tach", ["review_service", "revisions_store"]), ("import-linter", ["never an adapter", "kn.review_service", "kn.revisions_store"])]),
    ("service-lazy-imports-adapter", "lifecycle_service", "def f():\n    from knowledge.facts import revisions_store",
     [("tach", ["lifecycle_service", "revisions_store"]), ("import-linter", ["kn.lifecycle_service", "kn.revisions_store"])]),
    ("service-imports-git-adapter", "lifecycle_service", "from knowledge.base import private_git",
     [("tach", ["lifecycle_service", "private_git"]), ("import-linter", ["kn.lifecycle_service", "kn.private_git"])]),
    ("service-imports-its-facade", "add_fact_service", "from knowledge.app import add_fact",
     [("tach", ["add_fact_service", "add_fact"]), ("import-linter", ["kn.add_fact_service", "kn.add_fact"])]),
    ("service-imports-clock", "facts_batch_service", "from knowledge.base import clock",
     [("tach", ["facts_batch_service", "clock"]), ("import-linter", ["kn.facts_batch_service", "kn.clock"])]),
    ("service-imports-sqlite", "migrate_memory_service", "import sqlite3",
     [("import-linter", ["never an adapter", "kn.migrate_memory_service", "sqlite3"])]),
    ("service-imports-subprocess", "review_service", "def f():\n    import subprocess",
     [("import-linter", ["kn.review_service", "subprocess"])]),
    ("service-imports-uuid", "add_fact_service", "import uuid",
     [("import-linter", ["kn.add_fact_service", "uuid"])]),
    ("ids-adapter-imports-upward", "ids", "from knowledge.app import add_fact",
     [("tach", ["ids", "add_fact"])]),
    ("cli-imports-sqlite", "cli_main", "import sqlite3",
     [("import-linter", ["reach infrastructure only through use cases", "kn.cli_main", "sqlite3"])]),
    ("cli-imports-subprocess", "cli_main", "def f():\n    import subprocess",
     [("import-linter", ["kn.cli_main", "subprocess"])]),
    ("cli-imports-os", "cli_lifecycle", "import os",
     [("import-linter", ["kn.cli_lifecycle", "os"])]),
    ("cli-imports-write-adapter", "cli_migrate", "from knowledge.facts import add_fact_store",
     [("tach", ["cli_migrate", "add_fact_store"]), ("import-linter", ["kn.cli_migrate", "kn.add_fact_store"])]),
    ("cli-imports-ids-adapter", "cli_main", "from knowledge.base import ids",
     [("tach", ["cli_main", "ids"]), ("import-linter", ["kn.cli_main", "kn.ids"])]),
    ("cli-imports-clock", "cli_facts_batch", "from knowledge.base import clock",
     [("tach", ["cli_facts_batch", "clock"]), ("import-linter", ["kn.cli_facts_batch", "kn.clock"])]),
    ("inbox-imports-os", "inbox", "import os",
     [("import-linter", ["kn.inbox", "os"])]),
    ("serving-imports-fact-queries", "inbox", "from knowledge.recall import fact_queries",
     [("tach", ["inbox", "fact_queries"]), ("import-linter", ["only through modes", "kn.fact_queries"])]),
    ("subprocess-in-the-cli-app", "cli_main", "import subprocess",
     [("import-linter", ["import subprocess", "kn.cli_main", "subprocess"])]),
    # ---- a store never reaches back into a use case (the dependency points inward, never outward)
    ("store-imports-a-service", "revisions_store", "from knowledge.review import review_service",
     [("tach", ["revisions_store", "review_service"])]),
    ("store-imports-rules-edit-service", "privacy_store", "from knowledge.privacy import rules_edit_service",
     [("tach", ["privacy_store", "rules_edit_service"])]),
    ("store-imports-the-rules-edit-facade", "privacy_store", "from knowledge.app import rules_edit",
     [("tach", ["privacy_store", "rules_edit"])]),
    ("lock-adapter-imports-a-store", "locks", "from knowledge.facts import add_fact_store",
     [("tach", ["locks", "add_fact_store"])]),
    # ---- knowledge composes nothing itself: no store, no git (rules go through the rules_edit facade)
    ("knowledge-imports-privacy-store", "cli_main", "from knowledge.entities import privacy_store",
     [("tach", ["cli_main", "privacy_store"]), ("import-linter", ["reach infrastructure only through use cases", "kn.cli_main", "kn.privacy_store"])]),
    ("knowledge-imports-private-git", "cli_main", "from knowledge.base import private_git",
     [("tach", ["cli_main", "private_git"]), ("import-linter", ["reach infrastructure only through use cases", "kn.cli_main", "kn.private_git"])]),
    ("knowledge-imports-revisions-store", "cli_main", "from knowledge.facts import revisions_store",
     [("tach", ["cli_main", "revisions_store"]), ("import-linter", ["reach infrastructure only through use cases", "kn.cli_main", "kn.revisions_store"])]),
    ("knowledge-imports-rules-edit-service", "cli_main", "from knowledge.privacy import rules_edit_service",
     [("tach", ["cli_main", "rules_edit_service"])]),
    ("rules-edit-service-imports-adapter", "rules_edit_service", "from knowledge.entities import privacy_store",
     [("tach", ["rules_edit_service", "privacy_store"]), ("import-linter", ["never an adapter", "kn.rules_edit_service", "kn.privacy_store"])]),
    ("script-runner-imports-upward", "script_runner", "from knowledge.app import cli_main as knowledge",
     [("tach", ["script_runner", "cli_main"]), ("import-linter", ["kn.script_runner", "kn.cli_main"])]),
    ("domain-artist-rules-imports-sqlite", "artist_rules", "import sqlite3",
     [("import-linter", ["never touch the file system", "kn.artist_rules", "sqlite3"])]),
    ("domain-fact-ingest-rules-imports-os", "fact_ingest_rules", "import os",
     [("import-linter", ["kn.fact_ingest_rules", "os"])]),
    ("domain-fact-ingest-rules-imports-add-fact", "fact_ingest_rules", "from knowledge.app import add_fact",
     [("tach", ["fact_ingest_rules", "add_fact"]), ("import-linter", ["kn.fact_ingest_rules", "kn.add_fact"])]),
    ("domain-source-ingest-rules-imports-glob", "source_ingest_rules", "import glob",
     [("import-linter", ["kn.source_ingest_rules", "glob"])]),
    # ---- the base / client boundary: nothing outside client/ imports a client source (the shadow's `kncore`)
    ("base-imports-a-client-module", "privacy", "import music_store",   # a bare stem: only the shadow resolves it
     [("import-linter", ["never imports a client source", "kncore.privacy", "kn.music_store", "BROKEN"])]),
    ("base-imports-a-client-module-from-the-package", "privacy", "from knowledge_client import music_store",
     [("tach", ["privacy", "music_store"]), ("import-linter", ["never imports a client source", "kncore.privacy", "kn.music_store"])]),
    ("base-imports-a-client-module-lazily", "build_service", "def f():\n    import knowledge_client.music_service",
     [("import-linter", ["never imports a client source", "kncore.build_service", "kn.music_service"])]),
    ("base-ingest-step-imports-a-client-module", "seed_sources", "from knowledge_client import music_records",
     [("tach", ["seed_sources", "music_records"]), ("import-linter", ["never imports a client source", "kncore.seed_sources", "kn.music_records"])]),
    ("domain-music-ingest-rules-imports-pathlib", "music_ingest_rules", "from pathlib import Path",
     [("import-linter", ["kn.music_ingest_rules", "pathlib"])]),
    ("domain-measurement-rules-imports-sqlite", "measurement_rules", "import sqlite3",
     [("import-linter", ["kn.measurement_rules", "sqlite3"])]),
    ("domain-measurement-rules-imports-paths", "measurement_rules", "from knowledge.base import paths",
     [("tach", ["measurement_rules", "paths"]), ("import-linter", ["kn.measurement_rules", "kn.paths"])]),
    ("domain-build-rules-imports-shutil", "build_rules", "import shutil",
     [("import-linter", ["kn.build_rules", "shutil"])]),
    ("domain-build-rules-imports-clock", "build_rules", "from knowledge.base import clock",
     [("tach", ["build_rules", "clock"]), ("import-linter", ["kn.build_rules", "kn.clock"])]),
    ("domain-backfill-rules-imports-lock", "backfill_rules", "from knowledge.facts import add_fact_store",
     [("tach", ["backfill_rules", "add_fact_store"]), ("import-linter", ["kn.backfill_rules", "kn.add_fact_store"])]),
    ("build-imports-a-use-case", "build", "from knowledge.review import review_service",
     [("tach", ["build", "review_service"])]),
    ("adapter-imports-upward", "privacy_store", "from knowledge.app import add_fact",
     [("tach", ["privacy_store", "add_fact"])]),
    ("serving-imports-privacy-adapter", "inbox", "from knowledge.entities import privacy_store",
     [("tach", ["inbox", "privacy_store"]), ("import-linter", ["only through modes", "kn.privacy_store"])]),
]


# tach does not govern client/ (a client adds modules with no entry anywhere), so a case whose offending module lives
# there can only expect import-linter, and a case that expected nothing else is gone.
_CLIENT = ac.client_stems(CODE)
CASES = [(i, m, code, [e for e in ex if not (m in _CLIENT and e[0] == "tach")]) for i, m, code, ex in CASES]
CASES = [c for c in CASES if c[3]]


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_violation_is_reported(tree, case):
    _id, module, code, expectations = case
    _offend(tree, module, code)
    for tool, needles in expectations:
        rc, out = _check(tree, tool)
        assert rc != 0, f"{tool} did not fail for {_id}:\n{out}"
        for n in needles:
            assert n in out, f"{tool} output for {_id} lacks {n!r}:\n{out}"


def _repo_py_files():
    return [p for _, p in sorted(ac._source_files(CODE).items())]


def test_the_only_tach_ignore_is_the_cli_inbox_launcher_import():
    """Inventory of source-level exceptions: tach's inline `# tach-ignore` is how the one
    CLI -> serving edge is allowed, so there must be exactly that one, naming only `inbox`."""
    found = []
    for path in _repo_py_files():
        for line in _read(path).splitlines():
            if "tach-ignore" in line:
                found.append((os.path.basename(path), line.strip()))
    assert found == [("cli_inbox.py", "from knowledge.inbox import inbox  # tach-ignore knowledge.inbox.inbox")], found
    assert "tach-ignore" not in _read(TACH_TOML).replace("`# tach-ignore`", "").replace("# tach-ignore knowledge.inbox.inbox", "")


def test_exception_lists_are_exactly_the_documented_ones():
    """Every ignore_imports line is an exception someone has to justify; this pins the full list."""
    contracts = _il_contracts(_read(PYPROJECT))
    ignores = {cid: c.get("ignore_imports", []) for cid, c in contracts.items() if c.get("ignore_imports")}
    assert ignores == {
        "cli-never-imports-serving": ["kn.cli_inbox -> kn.inbox"],
        "subprocess-allowlist": ["kn.private_git -> subprocess", "kn.script_runner -> subprocess", "kn.acquisition_store -> subprocess",
                                 "kn.autobuild_store -> subprocess"],
    }, ignores
    assert "ignore_imports" not in contracts["domain-has-no-infrastructure"]
    assert "ignore_imports" not in contracts["use-cases-depend-on-ports"]
    assert "ignore_imports" not in contracts["serving-reads-facts-through-modes"]
    assert "ignore_imports" not in contracts["serving-never-imports-pipeline"]


def test_domain_list_is_a_ratchet_and_the_domain_is_pure_at_the_source_level():
    """Hexagonal architecture: the domain list may grow but never shrink or gain an exception.
    Each domain module must also parse to stdlib-only imports with no open()/print-to-disk calls,
    which catches what import-linter cannot see (importlib, __import__, builtins.open)."""
    import ast
    domain = {m.split(".", 1)[1] for m in _il_contracts(_read(PYPROJECT))["domain-has-no-infrastructure"]["source_modules"]}
    assert {"privacy", "modes", "claims_audit", "timestamps", "revisions", "review_rules", "fact_rules", "new_fact", "lifecycle_rules",
               "facts_batch_rules", "migrate_memory_rules", "normal_rules", "leak_rules",
               "artist_rules", "fact_ingest_rules", "source_ingest_rules", "music_ingest_rules",
               "measurement_rules", "build_rules", "backfill_rules"} <= domain, "a module was removed from the domain list; migrate it, do not drop it"
    for name in sorted(domain):
        tree = codebase.parse(_read(ac._source_files(CODE)[name]))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"open", "__import__", "exec", "eval"}, f"{name}.py:{node.lineno} calls {node.func.id}()"
                assert node.func.id != "print", f"{name}.py:{node.lineno}: the domain does not print"
            if isinstance(node, ast.Attribute) and node.attr in {"import_module"}:
                raise AssertionError(f"{name}.py:{node.lineno}: dynamic import in the domain")


def test_use_case_list_is_pinned_and_matches_the_ports_test():
    """The *_service modules are the use cases; each must be under the use-cases-depend-on-ports contract."""
    contracts = _il_contracts(_read(PYPROJECT))
    listed = {m.split(".", 1)[1] for m in contracts["use-cases-depend-on-ports"]["source_modules"]}
    on_disk = {n for n in ac.importable_stems(CODE) if n.endswith("_service")}
    assert listed == on_disk, f"a *_service module is outside the contract: {sorted(on_disk ^ listed)}"
    assert listed == {"review_service", "lifecycle_service", "add_fact_service", "facts_batch_service",
                      "migrate_memory_service", "rules_edit_service", "entities_service", "subjects_service", "subject_hierarchy_service", "queries_service", "scripts_service", "mcp_service",
                      "identity_service", "subject_identity_service", "source_ingest_service", "fact_ingest_service",
                      "export_service", "import_service", "snapshot_service", "restore_tables_service", "switch_service", "switch_back_service", "side_by_side_service",
                      "privacy_floor_service", "entity_link_service", "revision_apply_service",
                      "measurements_service",
                      "music_service", "artist_identity_service",
                      "normal_db_service",
                      "build_service", "docs_service", "autobuild_service", "migration_service", "refresh_service", "database_revision_service",
                      "database_curation_service"}   # build_service is a client source's use case in the pipeline ring


def _architecture_roles():
    roles = {}
    for line in _read(os.path.join(REPO, "docs", "architecture.md")).splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 4 and re.fullmatch(r"`[A-Za-z0-9_]+`", cells[0]):
            name = cells[0][1:-1]
            assert name not in roles, f"{name} is listed twice in docs/architecture.md"
            roles[name] = cells[2]
    return roles


def test_architecture_map_classifies_every_module_and_matches_the_contracts():
    """docs/architecture.md says what each module is; it must not drift from the code or the contracts."""
    roles = _architecture_roles()
    on_disk = set(ac.top_level_stems(CODE))
    client = set(ac.client_stems(CODE))
    on_disk -= client                      # client/ is the client's own: its modules need no row, shipped ones may have one
    assert on_disk <= set(roles) and set(roles) - on_disk <= client, (
        f"unclassified: {sorted(on_disk - set(roles))}; stale: {sorted(set(roles) - on_disk - client)}")
    contracts = _il_contracts(_read(PYPROJECT))
    domain = {m.split(".", 1)[1] for m in contracts["domain-has-no-infrastructure"]["source_modules"]}
    services = {m.split(".", 1)[1] for m in contracts["use-cases-depend-on-ports"]["source_modules"]}
    assert {n for n, r in roles.items() if r in ("model", "domain service", "pipeline rules")} == domain
    assert {n for n, r in roles.items() if r == "pipeline rules"} == PIPELINE_RULES
    assert {n for n, r in roles.items() if r == "model"} == MODEL
    assert {n for n, r in roles.items() if r in ("application service", "pipeline use case")} == services
    assert {n for n, r in roles.items() if r == "composition root"} == {"review", "lifecycle", "add_fact", "facts_batch", "migrate_memory", "rules_edit", "entities", "subjects", "queries", "scripts", "mcp", "container", "building", "normal_outputs", "music_ingest", "fact_ingest", "client_bootstrap", "bootstrap", "docs", "db_export", "db_snapshot", "autobuild", "refresh", "database_facts", "database_curation", "live_storage", "db_switch", "db_switch_back", "db_side_by_side"}
    driving = {m.split(".", 1)[1] for m in contracts["driving-adapters-no-infrastructure"]["source_modules"]}
    assert driving <= {n for n, r in roles.items() if r == "driving adapter"}
    allowed = {"model", "domain service", "application service", "infrastructure", "composition root", "composition helper", "pipeline rules",
               "driving adapter", "ETL adapter (driving, batch)", "pipeline use case"}
    assert set(roles.values()) <= allowed


def test_tach_layers_are_the_onion():
    """tach.toml's layers are the onion's rings, outermost first, and each module sits in the layer its role in
    docs/architecture.md names. `application` is inside `infrastructure`, so an application service importing
    an adapter is a layer violation, not just a missing allowlist entry; `model` is innermost."""
    cfg = _read(TACH_TOML)
    layers = re.search(r"^layers = \[(.*?)\]", cfg, re.M).group(1)
    assert [x.strip().strip('"') for x in layers.split(",")] == [
        "serving", "cli", "pipeline", "composition", "infrastructure", "application", "domain_services", "model"]
    expected = {"model": "model", "domain service": "domain_services", "application service": "application",
                "infrastructure": "infrastructure", "composition root": "composition",
                "ETL adapter (driving, batch)": "pipeline", "pipeline rules": "pipeline", "pipeline use case": "pipeline",
                "composition helper": "composition"}
    tach = _tach_modules(cfg)
    for name, role in _architecture_roles().items():
        if name not in tach:          # the client's own modules: tach does not govern client/
            continue
        layer = tach[name]["layer"]
        if role == "driving adapter":
            assert layer in ("cli", "serving"), f"{name} is a driving adapter but tach has it in {layer}"
        else:
            assert layer == expected[role], f"{name} is a {role} but tach has it in {layer}"


def test_model_ring_is_pinned_and_the_contract_forbids_every_other_module():
    """The model is the onion's centre: tach's `model` layer, the import-linter contract's sources and the
    pinned MODEL set must agree, and the contract must forbid every module outside it (a new module is
    caught by test_every_module_is_classified_in_both_configs first, then has to be added here)."""
    contract = _il_contracts(_read(PYPROJECT))["model-is-innermost"]
    sources = {m.split(".", 1)[1] for m in contract["source_modules"]}
    forbidden = {m.split(".", 1)[1] for m in contract["forbidden_modules"]}
    tach_model = {n for n, m in _tach_modules(_read(TACH_TOML)).items() if m["layer"] == "model"}
    assert sources == tach_model == MODEL
    client = set(ac.client_stems(CODE))
    assert forbidden - client == set(ac.importable_stems(CODE)) - client - MODEL
    assert "ignore_imports" not in contract


def test_driving_adapters_are_forbidden_every_infrastructure_module_but_the_script_launcher():
    """The outermost ring reaches data only through composition roots: the contract must name every module
    tach puts in the infrastructure layer, with no exception."""
    contract = _il_contracts(_read(PYPROJECT))["driving-adapters-no-infrastructure"]
    forbidden = {m.split(".", 1)[1] for m in contract["forbidden_modules"] if m.startswith("kn.")}
    infra = {n for n, m in _tach_modules(_read(TACH_TOML)).items()
             if m["layer"] == "infrastructure" and "." not in n}
    assert infra <= forbidden, f"driving adapters may import these infrastructure modules: {sorted(infra - forbidden)}"


ENTRY_POINTS = {"container", "build", "normal_db", "backfill_dates", "backfill_source_keys", "backfill_extracted_hashes",
                "backfill_snapshot_date", "export_music_taste", "clean_concerts_csv"}


CONFIGURATION_READERS = {"container", "build", "normal_db"}   # the tools reach it through the container


def test_only_entry_points_read_the_configuration():
    """`paths` is how configuration is read. Only the places a process starts may import it; everything else is
    handed a Locations. tach's allowlist is the enforcement, this pins who is on it."""
    importers = {n for n, m in _tach_modules(_read(TACH_TOML)).items() if "knowledge.base.paths" in m.get("depends_on", [])}
    assert importers == CONFIGURATION_READERS, (
        f"unexpected: {sorted(importers - CONFIGURATION_READERS)}; gone: {sorted(CONFIGURATION_READERS - importers)}")


def _all_source_trees():
    import ast
    for name, path in sorted(ac._source_files(CODE).items()):
        yield name, codebase.parse(_read(path))


def test_no_hidden_global_state_in_the_application():
    """No `global` statement, no memoised function (a cache is hidden state; textmatch's regex compile cache is
    a pure function of its argument), no module-level mutable container (a cache, a registry) in any module."""
    import ast
    allowed_cache = {"textmatch"}
    offenders = []
    for name, tree in _all_source_trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Global):
                offenders.append(f"{name}.py:{node.lineno}: global {', '.join(node.names)}")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in node.decorator_list:
                    target = d.func if isinstance(d, ast.Call) else d
                    text = ast.unparse(target)
                    if text.endswith(("lru_cache", "functools.cache", "cache")) and name not in allowed_cache:
                        offenders.append(f"{name}.py:{node.lineno}: memoised {node.name}()")
        for node in tree.body:
            if isinstance(node, ast.Assign):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                value = node.value
                empty_mutable = (isinstance(value, (ast.Dict, ast.List, ast.Set)) and not
                                 (getattr(value, "keys", None) or getattr(value, "elts", None))) or \
                    (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                     and value.func.id in ("dict", "list", "set", "defaultdict") and not value.args)
                if empty_mutable and names and not all(n.isupper() or n == "__all__" for n in names):
                    offenders.append(f"{name}.py:{node.lineno}: module-level mutable {names}")
                if any(n in ("DEPS", "PORTS") for n in names):
                    offenders.append(f"{name}.py:{node.lineno}: module-level {names} (compose() wires; nothing is built at import)")
    assert offenders == [], "\n".join(offenders)


def test_build_steps_import_no_infrastructure_module():
    """Everything a step touches outside its connection arrives on its context (`ctx.inputs`, `ctx.stores`): it
    imports no module from tach's infrastructure layer, only pure rules and other steps' helpers."""
    mods = _tach_modules(_read(TACH_TOML))
    infra = {n for n, m in mods.items() if m["layer"] == "infrastructure"}
    steps = [n for n, m in mods.items() if m["layer"] == "pipeline" and n not in ENTRY_POINTS
             and (n.startswith(("seed_", "link_", "apply_", "literature_", "facts", "concerts", "measurements", "scrobbles",
                                "music_", "shared", "snapshot_"))
                  or n in ("facts", "concerts", "shared"))]
    assert steps, "found no step modules"
    deps = {n: {_bare(d) for d in mods[n].get("depends_on", [])} for n in steps}
    bad = {n: sorted(deps[n] & infra) for n in steps if deps[n] & infra}
    assert bad == {}, f"steps importing infrastructure: {bad}"


def _layers():
    """Each module's layer: tach.toml's, and for the client's own modules (which tach does not govern) the one their
    row in docs/architecture.md names, so the I/O scans still know an infrastructure adapter when they see one."""
    layers = {n: m["layer"] for n, m in _tach_modules(_read(TACH_TOML)).items()}
    ring = {"infrastructure": "infrastructure", "composition root": "composition", "domain service": "domain_services",
            "application service": "application"}
    for name, role in _architecture_roles().items():
        if name not in layers and role in ring:
            layers[name] = ring[role]
    return layers


def test_raw_file_and_database_io_lives_only_in_adapters():
    """Every call that touches the disk, a sqlite file or a process (open, os file ops, sqlite3.connect, shutil,
    subprocess, tempfile) is in an infrastructure module. Nothing else does any: not the model, domain, application,
    composition, CLI, serving or step code, not the maintenance tools, not build.py, and not the normal-db builder
    and leak scanner (normal_db, leak_test), which work through the BuildFiles, NormalSource, NormalSink and LeakScan ports."""
    import ast
    banned = {"open", "glob.glob", "glob.iglob", "os.listdir", "os.scandir", "os.walk", "os.stat", "os.makedirs",
              "os.mkdir", "os.remove", "os.rename", "os.replace", "os.unlink", "os.path.exists", "os.path.isfile",
              "os.path.isdir", "os.path.getsize", "os.path.getmtime", "sqlite3.connect", "shutil.copy", "shutil.copy2",
              "shutil.move", "shutil.rmtree", "subprocess.run", "subprocess.call", "subprocess.Popen",
              "tempfile.gettempdir", "tempfile.TemporaryDirectory", "os.fdopen", "os.open", "Path"}
    layer = _layers()
    offenders = []
    for name, tree in _all_source_trees():
        if layer.get(name) == "infrastructure":
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and ast.unparse(node.func) in banned:
                offenders.append(f"{name}.py ({layer.get(name)}):{node.lineno}: {ast.unparse(node.func)}()")
    assert offenders == [], "\n".join(offenders)


def test_maintenance_tools_do_no_file_or_database_io_of_their_own():
    """The one-off tools (backfills, the exports) take a DataFiles / Inputs and read configuration once in main():
    they open no file and no sqlite database themselves."""
    import ast
    banned = {"open", "glob.glob", "os.listdir", "os.walk", "os.stat", "os.makedirs", "os.remove", "os.replace",
              "os.path.exists", "os.path.isfile", "os.path.isdir", "sqlite3.connect", "shutil.copy", "subprocess.run"}
    tools = {"backfill_dates", "backfill_source_keys", "backfill_extracted_hashes", "backfill_snapshot_date",
             "export_music_taste", "clean_concerts_csv"}
    offenders = []
    for name, tree in _all_source_trees():
        if name not in tools:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and ast.unparse(node.func) in banned:
                offenders.append(f"{name}.py:{node.lineno}: {ast.unparse(node.func)}()")
    assert offenders == [], "\n".join(offenders)


def test_build_steps_do_no_file_or_database_io_of_their_own():
    """A step reads through `ctx.inputs` (inputs_port) and writes through the connection it is given. It opens no
    file, globs no directory, checks no path on disk and opens no sqlite file itself; the entry-point tools
    (backfills, the exports) are the outer ring's own scripts and are not steps."""
    import ast
    banned_calls = {"open", "glob.glob", "glob.iglob", "os.listdir", "os.scandir", "os.walk", "os.stat", "os.makedirs",
                    "os.mkdir", "os.remove", "os.rename", "os.replace", "os.path.exists", "os.path.isfile",
                    "os.path.isdir", "os.path.getsize", "os.path.getmtime", "sqlite3.connect", "shutil.copy",
                    "shutil.move", "shutil.rmtree", "subprocess.run", "subprocess.call", "Path"}
    steps, offenders = [], []
    layer = _layers()
    for name, tree in _all_source_trees():
        if name in ENTRY_POINTS or name.endswith("_rules") or layer.get(name) == "infrastructure":
            continue    # a client source's own adapter (client/*_store.py) is infrastructure, not a step
        path = ac._source_files(CODE)[name]
        if os.path.relpath(path, os.path.dirname(CODE)).split(os.sep)[:2][-1] != "ingest" and os.path.dirname(path) != codebase.CLIENT_ROOT:
            continue
        steps.append(name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and ast.unparse(node.func) in banned_calls:
                offenders.append(f"{name}.py:{node.lineno}: {ast.unparse(node.func)}()")
    assert steps, "found no step modules"
    assert offenders == [], "\n".join(offenders)


def test_the_clock_has_no_ambient_value():
    """Time is a Clock object handed to whoever needs it: no module-level now()/frozen(), no ContextVar."""
    text = _read(os.path.join(CODE, "base", "clock.py"))
    assert "contextvars" not in text and "global " not in text
    from knowledge.base import clock
    assert not any(hasattr(clock, n) for n in ("now", "now_iso", "frozen"))


def test_application_services_import_no_system_module():
    """An application service gets every path from Locations and every effect from a port: it imports no os, sys,
    pathlib, subprocess or sqlite3 at all (the earlier rule allowed `os.path` string helpers)."""
    import ast
    forbidden = {"os", "sys", "posixpath", "ntpath", "pathlib", "subprocess", "sqlite3", "shutil", "tempfile", "glob", "io"}
    offenders = []
    for name, tree in _all_source_trees():
        if not name.endswith("_service"):
            continue
        for node in ast.walk(tree):
            mods = [a.name.split(".")[0] for a in node.names] if isinstance(node, ast.Import) else \
                [(node.module or "").split(".")[0]] if isinstance(node, ast.ImportFrom) else []
            for m in mods:
                if m in forbidden:
                    offenders.append(f"{name}.py:{node.lineno}: import {m}")
    assert offenders == [], "\n".join(offenders)


def test_composition_roots_import_only_what_they_use():
    """A composition root binds services to adapters and publishes its own functions. It must not re-export
    other modules' names (that hides where a name lives and lets callers reach infrastructure through it):
    every name a composition module imports has to be used in that module."""
    import ast
    roles = _architecture_roles()
    for name in sorted(n for n, r in roles.items() if r == "composition root"):
        tree = codebase.parse(_read(ac._source_files(CODE)[name]))
        imported = {}
        for node in tree.body:
            if isinstance(node, ast.Import):
                for a in node.names:
                    imported[(a.asname or a.name).split(".")[0]] = node.lineno
            elif isinstance(node, ast.ImportFrom):
                for a in node.names:
                    imported[a.asname or a.name] = node.lineno
        used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        unused = {k: v for k, v in imported.items() if k not in used}
        assert not unused, f"{name}.py re-exports instead of using: {unused}"


def test_inbox_imports_only_pure_rule_modules_and_the_standard_library():
    """Direct check on the real file, independent of both tools: serving holds no write logic."""
    import ast
    tree = codebase.parse(_read(os.path.join(CODE, "inbox", "inbox.py")))
    local = set(ac.importable_stems(CODE))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module.split(".")[0])
    assert imported & local == {"fact_rules", "review_rules"}, imported & local   # pure inner-ring helpers; review and lifecycle arrive as `app`
    assert "sqlite3" not in imported


def test_unregistered_module_is_reported_by_tach(tree):
    """root_module = forbid: a new .py that is not in tach.toml fails, so adding a module forces
    choosing its layer and allowed imports."""
    (tree / ac.CODE / "brand_new.py").write_text("from knowledge.privacy import privacy\n")
    rc, out = _check(tree, "tach")
    assert rc != 0 and "brand_new" in out, out


def test_git_scan_flags_knowledge_running_git(tree):
    """knowledge.py may import subprocess (import-linter allows it), so a git call hidden there is
    caught by the AST scan instead."""
    _offend(tree, "cli_main", 'import subprocess\nsubprocess.run(["git", "status"])')
    problems = ac.scan_git_usage(str(tree / ac.CODE))
    assert any(p.startswith("cli_main.py") for p in problems), problems


@pytest.mark.parametrize("code", [
    'import subprocess\nsubprocess.call("git commit -am x", shell=True)',
    'import os\nos.system("ls")',
    'CMD = ["git", "-C", "x", "log"]',
])
def test_git_scan_flags_variants(tree, code):
    _offend(tree, "add_fact", code)
    assert ac.scan_git_usage(str(tree / ac.CODE)), code


def test_git_scan_allows_private_git(tree):
    _offend(tree, "private_git", 'import subprocess\nsubprocess.run(["git", "status"])')
    assert ac.scan_git_usage(str(tree / ac.CODE)) == []


@pytest.mark.parametrize("code", [
    'from knowledge.base import private_git\nprivate_git.ensure_clean_tree("repo")',
    'from knowledge.base.private_git import commit_private_change as commit\ncommit([], "message", "repo")',
    'from knowledge.base import private_git as pg\npg.describe_repo("repo")',
])
def test_git_scan_requires_the_private_git_port(tree, code):
    _offend(tree, "cli_entities", code)
    problems = ac.scan_git_usage(str(tree / ac.CODE))
    assert any("direct private_git call" in p for p in problems), problems


def test_shadow_rewrites_lazy_and_aliased_imports(tmp_path):
    """The shadow package must see function-level, aliased, multi-name and from-imports."""
    src, out = tmp_path / "src", tmp_path / "out"
    src.mkdir()
    out.mkdir()
    (src / "a.py").write_text("import os, b as bee\nfrom b import x\ndef f():\n    import c\n    from c import y\n")
    (src / "b.py").write_text("")
    (src / "c.py").write_text("")
    ac.make_shadow(str(src), str(out))
    text = (out / "kn" / "a.py").read_text()
    assert "import os, kn.b as bee" in text and "from kn.b import x" in text
    assert "import kn.c" in text and "from kn.c import y" in text


def test_unused_allowlist_entry_is_reported_by_tach(tree):
    """`exact = true`: a depends_on entry that is not imported any more fails, so the allowlists
    (including the `paths` one) cannot silently stay wider than the code."""
    _module_path(tree, "add_fact").write_text(
        "".join(f"import {d}\n" for d in _tach_modules(_read(TACH_TOML))["add_fact"]["depends_on"] if d != "knowledge.base.private_git"))
    rc, out = _check(tree, "tach")
    assert rc != 0 and "private_git" in out, out
