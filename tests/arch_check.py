"""Helpers for architecture enforcement (#36): run tach and import-linter, and build the
`kn` shadow package that lets import-linter see this flat-module repo.

Why a shadow package: import-linter (via grimp) only analyses *packages* (directories with an
__init__.py). `root_packages = ["add_fact", ...]` is rejected ("'add_fact' is a module, not a
package"), and this repo is deliberately flat. So `make_shadow()` copies every importable
top-level module into `<tmp>/kn/` and rewrites the *project-internal* import statements
(`import privacy` -> `import kn.privacy`, `from revisions import x` -> `from kn.revisions import x`).
The shadow copy is only ever parsed, never executed. Every import statement (top-level, lazy
inside a function, TYPE_CHECKING) is rewritten, so lazy imports are seen too.

The ETL steps and helpers live in ingest/ (a plain directory, listed as a second tach source root); the
shadow flattens it together with the repo root, so every module is `kn.<name>`.

Run both tools without pytest:   uv run python tests/arch_check.py
"""
import ast
import os
import re
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.dirname(sys.executable)
PLANNED_PREFIX = "#planned:"
SHADOW_PKG = "kn"
ROOT_PKG = "knowledge"
CODE = os.path.join("src", ROOT_PKG)
CLIENT_PKG = "knowledge_client"

# The ETL steps and helpers live in ingest/ (a plain directory on the source path, not a package), so their
# names are bare module names like every other module. Everything below treats the repo root and ingest/ as one
# flat namespace.
def _package_dirs():
    """ingest/, client/ and the responsibility packages: the folders whose modules are flattened into the shadow."""
    code = os.path.join(REPO, CODE)
    return tuple(sorted(d for d in os.listdir(code) if os.path.isfile(os.path.join(code, d, "__init__.py"))))


PACKAGE_DIRS = _package_dirs()


def client_dir(src_dir):
    """The optional client package beside the core one."""
    return os.path.join(os.path.dirname(os.path.normpath(src_dir)), CLIENT_PKG)


def _source_files(src_dir):
    """{module stem: path} for the package folder (`src/knowledge`), its folders, and the client package."""
    found = {}
    for d in (src_dir, *(os.path.join(src_dir, p) for p in PACKAGE_DIRS), client_dir(src_dir)):
        if os.path.isdir(d):
            for f in os.listdir(d):
                if f.endswith(".py") and not f.startswith("__"):
                    if f[:-3] in found:
                        raise ValueError(f"module name {f[:-3]!r} exists in both {os.path.dirname(found[f[:-3]]) or '.'} "
                                         f"and {d}: the flat kn.<name> shadow needs unique names")
                    found[f[:-3]] = os.path.join(d, f)
    return found


def top_level_stems(src_dir):
    return sorted(_source_files(src_dir))


def importable_stems(src_dir):
    return [s for s in top_level_stems(src_dir) if s.isidentifier()]


def enable_planned(text):
    """Turn every `#planned:` line into a live line (used by the negative tests so the planned
    layout is itself exercised, and by tests that check the planned entries are well formed)."""
    out = []
    for line in text.splitlines():
        if line.startswith(PLANNED_PREFIX):
            line = line[len(PLANNED_PREFIX):]
            if line.startswith(" "):
                line = line[1:]  # `#planned:     "x",` -> `    "x",` (indentation kept)
        out.append(line)
    return "\n".join(out) + "\n"


def planned_modules(text):
    """[(lineno, module)] for the `#planned: path = "name"` declarations in tach.toml."""
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        m = re.match(r'^#planned:\s*path = "(?:knowledge\.)?([a-z_]+)"', line)
        if m:
            found.append((n, m.group(1)))
    return found


def _shadow_name(name, pkg):
    """The shadow name of an imported module: `knowledge.privacy.modes` and `knowledge.ingest.facts` are `kn.modes`
    and `kn.facts` (the shadow is flat), and a package alone is `kn`."""
    if name in (ROOT_PKG, CLIENT_PKG):
        return pkg
    if name.startswith(CLIENT_PKG + "."):
        return ".".join([pkg, name.removeprefix(CLIENT_PKG + ".")])
    parts = name.removeprefix(ROOT_PKG + ".").split(".")
    if parts[0] in PACKAGE_DIRS:
        parts = parts[1:]
    return ".".join([pkg, *parts])


def _is_folder(module):
    """`knowledge` or one of its packages: what is imported from it is a module."""
    return module in (ROOT_PKG, CLIENT_PKG) or module in {f"{ROOT_PKG}.{p}" for p in PACKAGE_DIRS}


def _rewrite_internal_imports(source, names, pkg=SHADOW_PKG):
    tree = ast.parse(source)
    lines = source.encode().split(b"\n")
    edits = []  # (lineno0, col, old, new)
    def ours(module):
        first = module.removeprefix(ROOT_PKG + ".").split(".")[0]
        return first == CLIENT_PKG or module == ROOT_PKG or first in names or first in PACKAGE_DIRS

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if ours(a.name):
                    edits.append((a.lineno - 1, a.col_offset, a.name, _shadow_name(a.name, pkg)))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and ours(node.module):
            edits.append((node.lineno - 1, node.col_offset, node.module, _shadow_name(node.module, pkg)))
    for ln, col, old, new in sorted(edits, reverse=True):
        line = lines[ln]
        i = line.index(old.encode(), col)  # the module name is the first occurrence after the keyword
        lines[ln] = line[:i] + new.encode() + line[i + len(old):]
    return b"\n".join(lines).decode()


CORE_PKG = "kncore"


def client_stems(src_dir):
    """The module stems of the client package (the optional client sources: music, measurements, claims ...)."""
    folder = client_dir(src_dir)
    if not os.path.isdir(folder):
        return set()
    return {f[:-3] for f in os.listdir(folder) if f.endswith(".py") and f != "__init__.py" and f[:-3].isidentifier()}


def _core_view(text, core):
    """The shadow text of a CORE module for the second package: its imports of core modules become `kncore.<name>`
    and its imports of client modules stay `kn.<name>`, so the contract "kncore never imports kn" is exactly "the core
    never imports the client" (see pyproject.toml, the boundary contract)."""
    def one(m):
        return f"{m.group(1)}{m.group(2)} {CORE_PKG}.{m.group(3)}"
    text = re.sub(r"(?m)^(\s*)(from|import) kn\.(%s)\b" % "|".join(sorted(core)), one, text)

    def names(m):
        indent, listed, comment = m.group(1), m.group(2), m.group(3) or ""
        parts = [n.strip() for n in listed.split(",")]
        inner = [p for p in parts if p.split(" as ")[0] in core]
        outer = [p for p in parts if p not in inner]
        lines = [f"{indent}from {package} import {', '.join(group)}"
                 for package, group in ((CORE_PKG, inner), (SHADOW_PKG, outer)) if group]
        return "\n".join(lines) + comment
    return re.sub(r"(?m)^(\s*)from kn import ([A-Za-z_]\w*(?: as \w+)?(?:, *[A-Za-z_]\w*(?: as \w+)?)*)([ \t]*[#;].*)?$",
                  lambda m: names(m), text)


def make_shadow(src_dir, dest_dir):
    """Create dest_dir/kn/ from the importable top-level modules of src_dir (every module, client included), and
    dest_dir/kncore/: the same modules minus client/, with core-to-core imports pointing inside kncore. Returns the
    names."""
    names = importable_stems(src_dir)
    pkg = os.path.join(dest_dir, SHADOW_PKG)
    core_pkg = os.path.join(dest_dir, CORE_PKG)
    os.makedirs(pkg, exist_ok=True)
    os.makedirs(core_pkg, exist_ok=True)
    open(os.path.join(pkg, "__init__.py"), "w").close()
    open(os.path.join(core_pkg, "__init__.py"), "w").close()
    clients = client_stems(src_dir)
    core = set(names) - clients
    sources = _source_files(src_dir)
    for n in names:
        with open(sources[n], encoding="utf-8") as f:
            src = f.read()
        text = _rewrite_internal_imports(src, set(names))
        with open(os.path.join(pkg, n + ".py"), "w", encoding="utf-8") as f:
            f.write(text)
        if n in core:
            with open(os.path.join(core_pkg, n + ".py"), "w", encoding="utf-8") as f:
                f.write(_core_view(text, core))
    return names


def run_tach(project_dir):
    """`tach check` in project_dir (must hold tach.toml). Returns (returncode, output)."""
    p = subprocess.run([os.path.join(BIN, "tach"), "check"], cwd=project_dir,
                       capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def run_tach_external(project_dir):
    """`tach check-external` in project_dir: every third-party package a module imports must be declared in
    pyproject.toml, not merely arrive as another package's dependency. Returns (returncode, output)."""
    p = subprocess.run([os.path.join(BIN, "tach"), "check-external"], cwd=project_dir,
                       capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def run_import_linter(src_dir, config_path):
    """lint-imports over a shadow of src_dir using config_path (a pyproject.toml / .importlinter).
    Returns (returncode, output)."""
    with tempfile.TemporaryDirectory(prefix="arch-shadow-") as tmp:
        make_shadow(src_dir, tmp)
        env = dict(os.environ, PYTHONPATH=tmp + os.pathsep + os.environ.get("PYTHONPATH", ""))
        p = subprocess.run([os.path.join(BIN, "lint-imports"), "--config", config_path, "--no-cache"],
                           cwd=tmp, capture_output=True, text=True, env=env)
        return p.returncode, p.stdout + p.stderr


# ------------------------------------------------------------------ git-outside-private_git scan
_SPAWNERS = {"subprocess", "os", "pty", "asyncio"}


def _is_git_word(v):
    return isinstance(v, str) and (v == "git" or v.startswith("git "))


def scan_git_usage(src_dir, allowed=("private_git",)):
    """AST scan of every .py in the repo root and ingest/: a command list starting with
    "git", a "git ..." string passed to a process-spawning call, or any os.system/os.popen/
    os.exec*/os.spawn* call outside the allowed modules. Also rejects direct calls to the
    private_git adapter API outside its implementation, so application code must use PrivateGit.
    Returns a list of 'file:line: why'.
    Import-linter already limits who may import `subprocess`; this covers what that cannot,
    i.e. a permitted subprocess user (knowledge.py) quietly running git."""
    problems = []
    sources = _source_files(src_dir)
    for stem in sorted(sources):
        if stem in allowed:
            continue
        path = sources[stem]
        tree = ast.parse(open(path, encoding="utf-8").read())
        git_module_aliases = {"private_git"}
        git_function_aliases = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _shadow_name(alias.name, "").endswith(".private_git") or alias.name == "private_git":
                        git_module_aliases.add(alias.asname or alias.name)
            elif isinstance(node, ast.ImportFrom) and _is_folder(node.module or ""):
                git_module_aliases.update(a.asname or a.name for a in node.names if a.name == "private_git")
            elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[-1] == "private_git":
                for alias in node.names:
                    if alias.name in {"find_repo", "ensure_clean_tree", "commit_private_change", "is_detached", "describe_repo"}:
                        git_function_aliases.add(alias.asname or alias.name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                direct_adapter_call = (
                    isinstance(func, ast.Attribute) and func.attr in {
                        "find_repo", "ensure_clean_tree", "commit_private_change", "is_detached", "describe_repo"
                    } and isinstance(func.value, ast.Name) and func.value.id in git_module_aliases
                ) or (isinstance(func, ast.Name) and func.id in git_function_aliases)
                if direct_adapter_call:
                    problems.append(f"{stem}.py:{node.lineno}: direct private_git call (use the injected PrivateGit protocol)")
            if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
                first = node.elts[0]
                if isinstance(first, ast.Constant) and first.value == "git":
                    problems.append(f"{stem}.py:{node.lineno}: command list starts with 'git'")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Name) and node.func.value.id in _SPAWNERS:
                fn = node.func.attr
                if node.func.value.id == "os" and (fn in ("system", "popen") or fn.startswith(("exec", "spawn"))):
                    problems.append(f"{stem}.py:{node.lineno}: os.{fn}() (use private_git, or a subprocess call that is not git)")
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Constant) and _is_git_word(sub.value):
                        problems.append(f"{stem}.py:{node.lineno}: {node.func.value.id}.{fn}() runs git")
                        break
    return sorted(set(problems))


def main():
    """`uv run python tests/arch_check.py`: the same checks as tests/test_architecture.py."""
    rc1, out1 = run_tach(REPO)
    print(out1.strip())
    rc2, out2 = run_import_linter(os.path.join(REPO, CODE), os.path.join(REPO, "pyproject.toml"))
    print(out2.strip())
    git = scan_git_usage(os.path.join(REPO, CODE))
    for g in git:
        print("git outside private_git:", g)
    return 1 if (rc1 or rc2 or git) else 0


if __name__ == "__main__":
    sys.exit(main())
