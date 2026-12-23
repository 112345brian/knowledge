"""The production modules, listed in one place for every test that scans them.

A scan that finds nothing passes. These tests used to list the repo root each for itself, so a module moved into a
folder would have left their checks without any of them failing. Here the walk is recursive, and a walk that
misses the known modules raises instead of returning less.

A module's `rel` does not change when it moves between folders of the package: `privacy.py`, `ingest/facts.py`,
`client/music_service.py`. Module names are unique, so it identifies the file.
"""
import ast
import os
from typing import NamedTuple

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE_ROOT = os.path.join(REPO, "src", "knowledge")   # where the importable code lives
CLIENT_ROOT = os.path.join(REPO, "src", "knowledge_client")   # the optional client package; "client/..." to the tests
STEP_FOLDERS = ("ingest", "client")  # the two folders that are part of a module's identity
SKIP = {"tests", "docs", "scripts", "src", "node_modules"}
# If the walk does not reach these, it is looking in the wrong place.
SENTINELS = {"build_service.py", "privacy.py", "cli_main.py", "ingest/facts.py", "client/music_service.py"}
MINIMUM = 250


def packages():
    """The responsibility packages: every folder of the code root that holds an `__init__.py`, but `ingest` and
    `client`."""
    return tuple(sorted(d for d in os.listdir(CODE_ROOT)
                        if d not in STEP_FOLDERS and os.path.isfile(os.path.join(CODE_ROOT, d, "__init__.py"))))


def bare(name):
    """`knowledge.privacy.modes` -> `modes`, `knowledge.ingest.facts` -> `ingest.facts`, `knowledge_client.x` ->
    `client.x`."""
    if name == "knowledge_client" or name.startswith("knowledge_client."):
        return "client" + name.removeprefix("knowledge_client")
    if not name.startswith("knowledge."):
        return name
    name = name.removeprefix("knowledge.")
    head, _, rest = name.partition(".")
    return rest if rest and head in packages() else name


class _Bare(ast.NodeTransformer):
    """Rewrites imports of the `knowledge` package to the bare module names the scans compare against. The
    responsibility packages drop out of the name; `ingest` and `client` stay, as scans compare those."""

    def visit_Import(self, node):
        for alias in node.names:
            alias.name = bare(alias.name)
        return node

    def visit_ImportFrom(self, node):
        if node.level or not node.module:
            return node
        parts = node.module.split(".")
        if node.module == "knowledge" or parts[0] == "knowledge" and len(parts) == 2 and parts[1] in packages():
            return ast.copy_location(ast.Import(names=node.names), node)   # a package: the names are modules
        node.module = bare(node.module)
        return node


def parse(source, *args, **kwargs):
    """`ast.parse` for a test that looks at imports: `from knowledge.ingest import facts` reads as
    `from ingest import facts`. A scan that compared bare names against the full ones would pass on anything."""
    return _Bare().visit(ast.parse(source, *args, **kwargs))


class Module(NamedTuple):
    rel: str
    path: str
    name: str      # the module's stem
    folder: str    # "", "ingest" or "client"


def _walk(top, skip):
    for base, dirs, files in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d not in skip and not d.startswith((".", "__")))
        for f in sorted(files):
            if f.endswith(".py"):
                yield os.path.join(base, f)


def source(name):
    """The file of the module with this stem (`privacy`, or `ingest/facts`), wherever its package is."""
    wanted = name.removesuffix(".py") + ".py"
    found = [m.path for m in modules() if wanted in (m.rel, m.rel.split("/")[-1])]
    if len(found) != 1:
        raise AssertionError(f"no single module {name!r}: {found}")
    return found[0]


def path(rel):
    """A file of the program by the name tests use for it: a path under the code root if there is one (`schema.sql`,
    `ingest/facts.py`), else the module of that name in whichever package."""
    top, parts = CODE_ROOT, rel.split("/")
    if parts[0] == "client" and len(parts) > 1:
        top, parts = CLIENT_ROOT, parts[1:]
    direct = os.path.join(top, *parts)
    return direct if os.path.isfile(direct) else source(rel.split("/")[-1])


def dotted(module):
    """The import name of a module given by stem (`review_service`, `client.music_service`)."""
    found = os.path.relpath(path(module.replace(".", "/") + ".py"), os.path.dirname(CODE_ROOT))
    return found[:-3].replace(os.sep, ".")


def modules(*, tests=False):
    """Every production module; with `tests=True` the test files too, as `tests/<name>.py`."""
    found = []
    for top, path in [(top, p) for top in (CODE_ROOT, CLIENT_ROOT) for p in _walk(top, SKIP)]:
        parts = os.path.relpath(path, top).split(os.sep)
        if top == CLIENT_ROOT:
            parts = ["client", *parts]
        folder = parts[0] if len(parts) > 1 and parts[0] in STEP_FOLDERS else ""
        name = parts[-1]
        found.append(Module(f"{folder}/{name}" if folder else name, path, name[:-3], folder))
    rels = [m.rel for m in found if m.name != "__init__"]
    twice = sorted({r for r in rels if rels.count(r) > 1})
    if twice:
        raise AssertionError(f"two modules share a name: {twice}")
    missing = SENTINELS - set(rels)
    if missing or len(rels) < MINIMUM:
        raise AssertionError(f"the module scan is looking in the wrong place: {len(rels)} modules, missing {sorted(missing)}")
    if tests:
        found += [Module("tests/" + os.path.basename(p), p, os.path.basename(p)[:-3], "tests")
                  for p in _walk(os.path.join(REPO, "tests"), set())]
    return found
