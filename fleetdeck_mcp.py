"""fleetdeck — session control for Claude Code (unofficial). Formerly claude-cli-mcp.
An MCP server that hands whole tasks to Claude Code and returns the final result.

Internally it runs `claude -p <prompt> --output-format json`. Tasks run as detached
processes and their results are written to files in the state directory, so they
survive a client timeout or a server restart and can be fetched later with get_task.

The code lives in the fleetdeck package (docs/adapters.md): fleetdeck.tools (MCP tools), fleetdeck.policy,
fleetdeck.state, fleetdeck.notify, fleetdeck.terminals and fleetdeck.agents.claude. This module only re-exports
the entry point and the server object, for `python fleetdeck_mcp.py`, the server.py shim and existing imports.
"""

from fleetdeck.tools import main, mcp

__all__ = ["main", "mcp"]

if __name__ == "__main__":
    main()
