"""Serve one disposable Household Notes MCP tool pair on loopback."""

import argparse

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18765, help="Local MCP port")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Port must be between 1024 and 65535")

    server = MCPServer("Household Notes")
    note = "Water the basil on Friday."

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def read_note() -> str:
        """Read the example household note."""
        return note

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False))
    def replace_note(text: str) -> str:
        """Replace the example note in memory until the server stops."""
        nonlocal note
        note = text
        return note

    server.run("streamable-http", host="127.0.0.1", port=args.port, stateless_http=True)


if __name__ == "__main__":
    main()
