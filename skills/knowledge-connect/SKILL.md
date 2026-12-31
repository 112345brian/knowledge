---
name: knowledge-connect
description: Select and verify the knowledge base connection for the recall, record and freshness skills, including shared MCP, local-only installations and connection problems.
---

# Knowledge connection

Select once per workflow and reuse the connection. Stop if the user has disabled knowledge access. Never change privacy mode or fall back to a different store after an uncertain write.

1. Determine the desired route. The user's explicit choice wins. If present, read `knowledge/agent.toml` under `XDG_CONFIG_HOME` (default `~/.config`), and merge `agent.local.toml` over it. Supported keys are `mode = "mcp" | "local" | "auto"` and `url` (the expected HTTPS MCP endpoint). With no file, use `auto`.
2. For `mcp` or `auto`, discover the `knowledge` MCP tools (including deferred tools). If a URL is specified, check the current client's registration matches it. Use the exposed tools when the route matches. If unavailable, check `codex mcp get knowledge` or `claude mcp get knowledge` for registration and status only; never print credentials. A configured but disconnected, disabled, unauthorized or mismatched server is a connection problem. In `mcp` mode, a missing registration is also a problem. Do not use a local copy in these cases.
3. For `local`, or `auto` with no MCP registration, use the intended configured local installation. Run `knowledge-mcp --call list_subjects` with `{}` on stdin as a probe. If the command is absent, use `uv run --project <confirmed-knowledge-checkout> knowledge-mcp --call list_subjects`. It honors `KNOWLEDGE_CONFIG` or the usual `knowledge/config.toml` in the config directory. Missing config/database, off mode or an invalid cutover marker means unavailable; do not create or rebuild a database to recover.
4. If no route works, report the reason. For MCP setup on a new computer, register the configured URL only when the user requests setup. OAuth authorization happens in that client; do not copy another client's credentials. For a registered MCP connection that requires sign-in or a session restart, explain the specific action needed.

Use the same `search_facts`, `list_subjects`, and `add_fact` arguments in either mode. For local calls, send a JSON object to `knowledge-mcp --call <tool>` via stdin, using a JSON serializer for quoting. Parse the MCP result (locally, `result.content[0].text`); check `isError` or `error` before interpreting it. Local example:

```sh
printf '%s\n' '{"terms":"example","limit":5}' | knowledge-mcp --call search_facts
```

For setup, substitute the configured endpoint:

```sh
codex mcp add knowledge --url <url> --oauth-client-registration dcr
claude mcp add --scope user --transport http knowledge <url>
claude mcp login knowledge
```

Replace a mismatched existing user registration only when authorized to migrate it. Both transports apply the server's privacy and review rules. Keep private facts within the authorized conversation.
