"""Composition root for checking and rebuilding the generated documentation regions."""

__arbor__ = {"ring": "composition"}

from knowledge.docgen import docs_service
from knowledge.docgen.docs_service import DocsDeps
from knowledge.docgen.docs_store import RepoDocs
from knowledge.app.wiring import bind_all

API = ("build", "check")


def compose(root=None):
    return bind_all(docs_service, DocsDeps(RepoDocs(root) if root else RepoDocs()), API)

