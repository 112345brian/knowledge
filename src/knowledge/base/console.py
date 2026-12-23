"""Adapter for this process's console streams. Stateless; the module is the adapter.

tach layer `infrastructure`."""

__arbor__ = {"ring": "infrastructure"}

import os
import sys


def use_utf8(os_name=None, environ=None):
    """Windows encodes redirected output with the locale's code page, which cannot write much of what facts hold: make
    this process's output, and its Python children's, UTF-8. Elsewhere, leave both as they are."""
    if (os_name or os.name) != "nt":
        return
    (os.environ if environ is None else environ)["PYTHONIOENCODING"] = "utf-8"
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
