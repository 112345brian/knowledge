"""The path the MCP registration runs. The server is `knowledge.app.mcp_server`; this stays so no registration changes."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from knowledge.app.mcp_server import main

if __name__ == "__main__":
    sys.exit(main())
