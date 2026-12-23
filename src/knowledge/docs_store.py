"""Adapter for `DocsFiles`: reads and writes the repository's own docs and sources under one root directory."""

__arbor__ = {"ring": "infrastructure"}

import os
from typing import Dict
from knowledge import codepaths

PACKAGES = ("ingest", "client")   # sub-packages whose modules are listed by their bare name
HERE = codepaths.repo_dir()


class RepoDocs:
    def __init__(self, root: str = HERE):
        self.root = os.path.abspath(root)

    def _full(self, path: str) -> str:
        return os.path.join(self.root, *path.split("/"))

    def _code(self) -> str:
        return self._full("src/knowledge")

    def read(self, path: str) -> str:
        with open(self._full(path), encoding="utf-8", newline="") as f:
            return f.read().replace("\r\n", "\n")

    def write(self, path: str, text: str) -> None:
        with open(self._full(path), "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def module_sources(self) -> Dict[str, str]:
        """{bare module name: source} for the modules of `src/knowledge` and those of the ingest and client packages. A name
        used twice is an error: the architecture config keys modules by their bare name."""
        found: Dict[str, str] = {}
        for directory in (self._code(), *(os.path.join(self._code(), p) for p in PACKAGES)):
            if not os.path.isdir(directory):
                continue
            for f in sorted(os.listdir(directory)):
                if not f.endswith(".py") or f.startswith("__"):   # __init__ and the `python -m` hook
                    continue
                name = f[:-3]
                if name in found:
                    raise ValueError(f"module name {name!r} exists in more than one directory")
                with open(os.path.join(directory, f), encoding="utf-8") as fh:
                    found[name] = fh.read()
        return found

    def client_module_names(self):
        directory = os.path.join(self._code(), "client")
        return tuple(sorted(f[:-3] for f in os.listdir(directory)
                            if f.endswith(".py") and f != "__init__.py")) if os.path.isdir(directory) else ()
