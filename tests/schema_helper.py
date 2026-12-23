"""The full schema text for tests that need the optional client tables too: schema.sql plus every client fragment."""
import codebase
from knowledge.app import client_bootstrap
import os

from knowledge.build import build_rules

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE = os.path.join(REPO, "src", "knowledge")


def full_schema(sources=None):
    """schema.sql plus the fragments of `sources` (default: every client source)."""
    names = client_bootstrap.registry().schema_files(client_bootstrap.registry().names if sources is None else sources)
    return "\n".join(open(codebase.path(n)).read() for n in names)
