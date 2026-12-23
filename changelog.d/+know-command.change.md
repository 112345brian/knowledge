The command is now `know` (`uv run know build`, `uv run know search ...`) and the code is an installable package in
`src/knowledge`. `python knowledge.py` is gone: run `uv sync` once, then `uv run know autobuild --install` again if the
background rebuild was installed. Restart the MCP server; its registration (`mcp_server.py`) stays as it is.
