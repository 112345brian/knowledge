"""The MCP server's reads and writes, held to the session's mode (off / normal / private; the rules are in `modes`).

Infrastructure ring (tach layer `infrastructure`): the adapter that gives `mcp_port.FactLookup` its mode-filtered answer
(over `modes_store`, the only reader that applies the filter in SQL) and wraps the add-fact use case so an `off`
database refuses a write before anything is touched. `normal` hides private facts and subjects exactly as the CLI's
normal mode does; `private` sees everything; `off` raises `modes.ModeOff` on every read and write, which the MCP
use case reports as a tool error.

Writes are otherwise unchanged: the visibility and review rules of an MCP fact are in `mcp_rules` and `new_fact`.
"""

__arbor__ = {"ring": "infrastructure"}

import sqlite3

from knowledge.recall import fact_queries
from knowledge.privacy import modes
from knowledge.recall import modes_store
from knowledge.recall.fact_reads_port import FactQueryError


class ModedFactLookup:
    """`mcp_port.FactLookup` over `modes_store`: each call opens a read-only connection and closes it."""

    def __init__(self, db_path, session):
        self._db_path = db_path
        self._session = session

    def _read(self, fn, *args, **kwargs):
        modes.readable(self._session, "reading the knowledge base")   # off: refuse before the file is even opened
        con = fact_queries.connect(self._db_path)
        try:
            return fn(self._session, con, *args, **kwargs)
        except sqlite3.OperationalError as e:
            raise FactQueryError(str(e)) from e
        finally:
            con.close()

    def search_facts(self, terms, **filters):
        """Matching facts under the mode: private facts and private subjects never appear in normal mode."""
        def search(session, con):
            if "status" in filters or session.mode is not modes.Mode.private:
                rows = modes_store.search_facts(session, con, terms, **filters)
            else:
                # Private mode has no status restriction. Filter before applying the requested limit.
                limit = filters.pop("limit", 20)
                kept = ("active", "pending") if filters.get("include_pending") else ("active",)
                matches = modes_store.search_facts(session, con, terms, limit=modes.MAX_LIMIT, **filters)
                rows = [r for r in matches if r["status"] in kept][:limit]
            results = []
            for row in rows:
                detail = modes_store.get_fact(session, con, row["id"], filters.get("include_pending", False))
                if detail is not None:
                    results.append({**row, "source_key": detail["source_key"], "sources": detail["sources"]})
            return results

        return self._read(search)

    def list_subjects(self, include_pending=False):
        """The subjects the mode may see, with their visible-fact counts."""
        # The visible-fact count is `modes_store`'s (active facts; everything in private mode), so pending ones
        # are not counted separately here.
        return self._read(modes_store.list_subjects)


class ModedCapture:
    """`mcp_port.FactCapture` that refuses every write while the mode is `off`, else defers to `inner`."""

    def __init__(self, inner, session):
        self._inner = inner
        self._session = session

    def record_fact(self, fact, data_path=None, db_path=None, allow_dirty=False):
        """Record `fact` through the inner use case, or raise `modes.ModeOff` without touching anything."""
        modes.readable(self._session, "writing")
        return self._inner.record_fact(fact, data_path=data_path, db_path=db_path, allow_dirty=allow_dirty)
