"""Compatibility shim: configs from before the rename run `uv run --directory <repo> server.py`.
The server is fleetdeck_mcp.py now; new configs should run `fleetdeck-mcp` (see README)."""
from fleetdeck_mcp import main

if __name__ == "__main__":
    main()
