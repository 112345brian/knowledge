# Skills

Four composable skills teach Codex and Claude to use the knowledge base in conversation. They use the same tools (`search_facts`, `list_subjects`, `add_fact`) through a connected [MCP server](mcp.md) or through a configured local-only installation. Each workflow delegates backend selection to `knowledge-connect`, and the record and freshness skills reuse recall in lookup-only mode.

| Skill (`skills/<name>/`) | What it does |
| --- | --- |
| `knowledge-connect` | Select and verify the configured remote or local connection once per workflow. |
| `knowledge-recall` | Search before answering anything the base may already know; cite trust level and recheck date; "not recorded" is not "false". |
| `knowledge-record` | Search, then `add_fact` once per claim with a source quote, honest trust and freshness. Sourced claims from research are added without asking and always reported; what the user says about themselves needs their request or agreement. |
| `knowledge-freshness` | Compare each fact's `recheck_by` with today and offer to re-verify what is past it. |

Search and list rows carry `recheck_by` for this. Visibility and mode stay the server's decision (`mcp_mode` in the config file, default `normal`: private facts are not returned): the skills never filter private facts themselves.

## Install

For shared access, connect agent clients to the HTTPS MCP server using the instructions in [Persistent MCP server](mcp.md#persistent-mcp-server). For a local-only installation, configure the local database and install `knowledge-mcp` with `uv tool install -e .` from the checkout. The skills prefer a registered MCP server and fall back to the local command when no server is registered. A disconnected registered server does not cause a separate local copy to receive writes.

To make the intended route portable, optionally put `agent.toml` under the knowledge config directory (normally `~/.config/knowledge`). A shared configuration can specify a single remote endpoint:

```toml
mode = "mcp"
url = "https://knowledge.example.com/mcp"
```

`mode = "mcp"` requires the registered server to match the configured URL. `mode = "local"` explicitly selects the local installation, and `mode = "auto"` (the default) detects the MCP registration first. An optional `agent.local.toml` overrides settings on a particular computer. These files contain no OAuth credentials. Register and authorize each new client with the remote endpoint once.

**Claude Code.** Copy or link the skill folders into `~/.claude/skills/`:

```bash
cp -R skills/knowledge-* ~/.claude/skills/
```

If you manage `~/.claude/skills` with a dotfiles tool, put the folders in its source tree instead.

**Codex.** Copy or link the same skill folders into `~/.agents/skills/`.

When installing through a skill manager, configure it to expose each skill to both clients and synchronize its managed source instead of maintaining separate live copies.

**Claude Desktop (chat).** Add the same server to `claude_desktop_config.json` (Settings > Developer > Edit Config), with absolute paths, and restart:

```json
{
  "mcpServers": {
    "knowledge": {
      "command": "/path/to/uv",
      "args": ["run", "--project", "/path/to/knowledge", "python", "/path/to/knowledge/mcp_server.py"]
    }
  }
}
```

Then zip the skills and upload each in Settings > Capabilities > Skills ("Upload a skill"; one ZIP per skill folder):

```bash
cd skills && for d in knowledge-*; do zip -r "$d.zip" "$d"; done
```

Skills uploaded there belong to your account. Clients must support the configured MCP transport and authentication to use the tools.
