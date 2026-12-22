# MCP server

`mcp_server.py` lets Claude research a topic and add what it finds to the knowledge repository.

Register it as a local stdio server for every folder you work in (use absolute paths for `uv` and for your checkout):

```bash
claude mcp add --scope user knowledge -- /path/to/uv run --project /path/to/knowledge python /path/to/knowledge/mcp_server.py
```

- Without `--scope user` the server is registered for the current folder only.
- `command -v uv` prints the path of `uv`. A bare `uv` fails in apps that do not start from a login shell, because it is not on their `PATH`.
- `claude mcp get knowledge`, run from another folder, shows whether it connects. Sessions already open see the server after a restart.
- The server runs the code that is checked out at that path, whatever branch it is on.

## Tools

| Tool | CLI twin | What it does |
| --- | --- | --- |
| `search_facts` | `search` | Full-text search of the built `knowledge.db`; check it before adding. |
| `list_subjects` | `subjects` | Existing subjects, to file a new fact under one. |
| `add_fact` | `add-fact` | Record one fact with its source quote, trust level and freshness. |

## Mode

The server runs under the `mcp_mode` setting in the config file (or `KNOWLEDGE_MCP_MODE`), fixed for the life of the process:

| `mcp_mode` | Reads | Writes |
| --- | --- | --- |
| `normal` (default) | Only `normal` facts on non-private subjects, active only; private subjects are not listed. | `add_fact` works (new facts are private and pending by default). |
| `private` | Everything. | `add_fact` works. |
| `off` | Every tool call is refused. | Refused. |

`list_subjects` counts the facts the mode may see; its `include_pending` flag does not change the counts, and in `private` mode they include every status.

Set `mcp_mode = "private"` if you want the assistant to see your private facts. Restart the client after changing it.

## What the server decides, not Claude

- A fact added here is always `captured_via: mcp`, and `private` unless asked otherwise (a privacy rule may still raise it).
- It is `pending` until a person approves it (`knowledge.py approve` or the inbox), with one exception, below.
- **Automatic approval.** The server opens `source_url` itself and looks for `source_quote` word for word (only line breaks and spacing may differ). If it is there, and the fact is stored `normal`, is not personal, is not an original claim and does not claim trust `verified`, it is stored `active`. Its notes then say `Auto-approved: quote found word for word at <link>`. In every other case it stays pending and the reply says why.
- The check proves the words are in the source, not that the statement reads them correctly, and it does not look for facts that conflict.
- Only `https` pages on public addresses are read. PubMed and PMC links go through NCBI's interface for programs (the abstract, or the full text when PMC allows it). PDFs and sites that refuse programs cannot be checked.
- `source_quote` is required; `session_id` defaults to an id generated per server run.
- Freshness is required: `recheck_by`, or `no_decay` with a `recheck_rationale`.
- Arguments the schema does not list are refused, not ignored. A dirty private repo refuses the write; a fact written but not committed comes back as an error naming the file.
- A fact with the same subject and statement as a recorded one (ignoring case and spacing) is refused, with the recorded fact's key, even when search cannot show that fact because it is pending or private. A reworded claim is not caught.
- Search reads the last built database. With the background rebuild installed (`knowledge.py autobuild --install`), a new fact shows up about two minutes after the last change; otherwise after `knowledge.py build`.

## Layers

| Module | Layer | I/O |
| --- | --- | --- |
| `mcp_server` | serving | the only one: reads lines from stdin, writes replies to stdout |
| `mcp` | composition | none; binds the use case to the mode-aware adapters below |
| `mcp_moded_store` | infrastructure | reads the database read-only (`modes_store`) and wraps `add_fact`; refuses everything when the mode is `off` |
| `source_page_store` | infrastructure | reads the page a fact cites over https |
| `mcp_service` | application | none; one JSON-RPC line in, one reply out, through ports |
| `mcp_rules`, `quote_check_rules`, `mcp_port` | domain services | none; tool catalog, argument checks, reply wording, the quote match, ports |

`tests/test_mcp_service.py` fails if a core module imports an I/O module or calls `print`/`open`.

The server runs as the user and can read private facts: keep it a stdio child of your own client, never a network service.
