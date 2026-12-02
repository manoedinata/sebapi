"""``python -m sebapi`` runs the MCP stdio server."""

from .mcp import main

if __name__ == "__main__":
    raise SystemExit(main())
