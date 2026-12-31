---
name: knowledge-freshness
description: Check recalled knowledge for due or overdue verification, or respond to a request to review stale facts. Propose re-verification and preserve fact history.
---

# Knowledge freshness

Use `knowledge-recall` in lookup-only mode for the relevant topic, or reuse its existing results and connection. Obtain today's date from the environment; compare dated `recheck_by` values and distinguish overdue, due within two weeks, current, and no-decay. Report statement, subject, trust and date for relevant overdue or soon-due facts. If freshness is absent or a date cannot be resolved, say so.

When the user requests re-verification, consult the original source where possible:

- If still true, explain the evidence and proposed date. With authorization on the authoritative host, `know edit <source_key> --recheck-by YYYY-MM-DD --reason "..."` appends a revision. A remote MCP client cannot edit an existing fact, so ask the owner to curate it on the host.
- If changed, show the old and new claim side by side. Invoke `knowledge-record` only after the user approves the conflicting claim; leave the old revision intact.

MCP search is topic-based with a result limit. For an exhaustive audit, explain that the remote interface has no full freshness listing. On the authoritative host `know audit-claims` checks stale claim premises. Never equate overdue with false or silently re-verify and rewrite many facts.
