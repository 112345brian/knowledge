"""Composition root for the MCP use case: binds `mcp_service` to the single-fact use case (`add_fact`) and the
read side (`queries`), and publishes `handle_line`. `session_id` is supplied by the entry point (`mcp_server`),
so nothing here generates an identifier or reads the environment.

Composition ring (tach layer `composition`): the one place that picks the concrete adapters for the MCP use case; `mcp_server` calls it."""

__arbor__ = {"ring": "composition"}

from dataclasses import dataclass

from knowledge.mcp import mcp_service
from knowledge.mcp.access_assertion import AccessAssertion
from knowledge.app.wiring import bind_all


@dataclass(frozen=True)
class RunSession:
    """The `Session` port: the identifier this server run stamps on the facts it records."""
    session_id: str


def compose(add_fact_api, queries_api, session_id, source_pages):
    """`handle_line(line)` wired to these use cases; each is checked against its port at startup."""
    deps = mcp_service.McpDeps(capture=add_fact_api, lookup=queries_api, session=RunSession(session_id),
                              source_pages=source_pages)
    return bind_all(mcp_service, deps, ("handle_line",))


def access_assertion(issuer, audience, key_client):
    """The check the HTTP transport runs on every request (`access_assertion.AccessAssertion`)."""
    return AccessAssertion(issuer, audience, key_client)
