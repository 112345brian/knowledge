# MCP server

`mcp_server.py` lets Claude research a topic and add what it finds to the knowledge repository.

## Persistent MCP server

Run the service on the computer holding the authoritative database. Keep the writable SQLite database outside any
file-sync directory. If the installation still builds from files, take a snapshot, confirm the input repository
contains the latest facts and run `know db switch --dry-run` followed by `know db switch`. Use `know db refresh`
when derived input data needs to be imported, and `know db snapshot` for backups.

Create a Cloudflare Zero Trust Access application for the HTTPS hostname. Add an Allow policy for the intended
account identities, enable Managed OAuth and allow localhost and loopback redirects. Obtain the team's HTTPS URL
and the application's AUD tag from Access application settings. Start the HTTP transport with those values:

```sh
uv run python mcp_server.py --http --port 8790 --access-issuer https://TEAM.cloudflareaccess.com --access-audience AUD_TAG
```

It binds only to loopback and serves stateless Streamable HTTP at `http://127.0.0.1:8790/mcp`. Configure a named
Cloudflare tunnel to publish a dedicated HTTPS hostname forwarding `/mcp` to that origin. Use `mcp_mode = "normal"`
for shared agents, and keep the local review inbox on loopback. Cloudflare handles client OAuth discovery,
authentication and token renewal. The origin verifies each signed `Cf-Access-Jwt-Assertion` against the configured
team keys, issuer, audience and expiry before allowing a tool request.

Run the server using the host's service manager with restart-on-failure and schedule daily verified snapshots.
On Windows, Task Scheduler can start the server at sign-in with no execution time limit, and a separate daily task
can run `know db snapshot --dir BACKUP_DIR --keep 30`. Boot-time execution under a service account requires
appropriate Windows permissions and access to the configured data paths.

On each client computer, register the endpoint, replacing the example hostname, then sign in through Cloudflare:

```sh
codex mcp add knowledge --url https://knowledge.example.com/mcp --oauth-client-registration dcr
claude mcp add --scope user --transport http knowledge https://knowledge.example.com/mcp
claude mcp login knowledge
```

For claude.ai and the Claude mobile apps, first add `https://claude.ai/api/mcp/auth_callback` to the Access
application's Managed OAuth **Allowed redirect URIs**; allowing localhost and loopback does not cover it. Then, on
claude.ai, add a custom connector with the same `/mcp` URL and sign in through Cloudflare. The connector is then
available in the mobile apps too, while the computer running the server is on.

Every connected agent uses the same database. Search before researching and before recording a new fact. Writes
appear in the authoritative database immediately, subject to visibility and review status. Never run the build on a
client to update this database. Install the composable knowledge skills and optionally configure the expected endpoint in `agent.toml` as described in [Skills](skills.md).

## Local stdio transport

Register it as a local stdio server for every folder you work in (use absolute paths for `uv` and for your checkout):

```bash
claude mcp add --scope user knowledge -- /path/to/uv run --project /path/to/knowledge python /path/to/knowledge/mcp_server.py
```

- Without `--scope user` the server is registered for the current folder only.
- `command -v uv` prints the path of `uv`. A bare `uv` fails in apps that do not start from a login shell, because it is not on their `PATH`.
- `claude mcp get knowledge`, run from another folder, shows whether it connects. Sessions already open see the server after a restart.
- The server runs the code that is checked out at that path, whatever branch it is on.

For local-only clients without an MCP registration, install the `knowledge-mcp` command (`uv tool install -e .` in the checkout) or run it through `uv run --project /path/to/knowledge`. It accepts exactly one JSON arguments object on stdin and returns the same JSON-RPC result as MCP, including `result.isError`, with exit status 1 for a refused tool call. It loads the user's existing configuration and honors `mcp_mode` and fact review rules.

```sh
echo '{}' | knowledge-mcp --call list_subjects
echo '{"terms":"example terms","limit":5}' | knowledge-mcp --call search_facts
```

Use this path only for the intended local database when there is no registered MCP server, or when the user explicitly requests local access.

## Tools

| Tool | CLI twin | What it does |
| --- | --- | --- |
| `search_facts` | `search` | Full-text search with fact keys, source names and locators, trust and freshness; check it before adding. |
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
- It is `pending` until a person approves it (`know approve` or the inbox), with one exception, below.
- **Automatic approval.** The server opens `source_url` itself and looks for `source_quote` word for word (only line breaks and spacing may differ). If it is there, and the fact is stored `normal`, is not personal, is not an original claim and does not claim trust `verified`, it is stored `active`. Its notes then say `Auto-approved: quote found word for word at <link>`. In every other case it stays pending and the reply says why.
- The check proves the words are in the source, not that the statement reads them correctly, and it does not look for facts that conflict.
- Only `https` pages on public addresses are read. PubMed and PMC links go through NCBI's interface for programs (the abstract, or the full text when PMC allows it). PDFs and sites that refuse programs cannot be checked.
- `source_quote` is required; `session_id` defaults to an id generated per server run.
- Freshness is required: `recheck_by`, or `no_decay` with a `recheck_rationale`.
- Arguments the schema does not list are refused, not ignored. A dirty private repo refuses the write; a fact written but not committed comes back as an error naming the file.
- A fact with the same subject and statement as a recorded one (ignoring case and spacing) is refused, with the recorded fact's key, even when search cannot show that fact because it is pending or private. A reworded claim is not caught.
- Search reads the authoritative database immediately in database mode. In file mode it reads the last build.

## Layers

| Module | Layer | I/O |
| --- | --- | --- |
| `mcp_server` | serving | reads and writes stdio or authenticated HTTP requests |
| `mcp` | composition | none; binds the use case to the mode-aware adapters below |
| `mcp_moded_store` | infrastructure | reads the database read-only (`modes_store`) and wraps `add_fact`; refuses everything when the mode is `off` |
| `source_page_store` | infrastructure | reads the page a fact cites over https |
| `access_assertion` | infrastructure | fetches the team's signing keys and checks each HTTP request's assertion |
| `mcp_service` | application | none; one JSON-RPC line in, one reply out, through ports |
| `mcp_rules`, `quote_check_rules`, `mcp_port` | domain services | none; tool catalog, argument checks, reply wording, the quote match, ports |

`tests/test_mcp_service.py` fails if a core module imports an I/O module or calls `print`/`open`.

The HTTP transport requires a valid Cloudflare Access JWT for every request, rejects browser origins, and listens exclusively on loopback. Use an HTTPS tunnel for remote connections.
