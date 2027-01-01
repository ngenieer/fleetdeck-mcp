"""The few places where mcp 1.x (>=1.30) and 2.x differ for fleetdeck, in one module.

- The high-level server class: `mcp.server.fastmcp.FastMCP` in 1.x, `mcp.server.mcpserver.MCPServer` in 2.x (same
  decorators, tool registration and `run()`; importing `mcp.server.fastmcp` raises ModuleNotFoundError in 2.x).
- `call_tool`: 2.x passes the request's Context as a third argument (1.x has `get_context()` instead, removed in 2.x).
- Protocol-type attributes: camelCase in 1.x (`clientInfo`, `protocolVersion`), snake_case in 2.x. Constructors
  accept both, so only reads go through `attr()`.
- Server-initiated requests (elicitation): 2.x refuses them on a 2026-07-28 connection (NoBackChannelError);
  `can_send_request()` says whether this request may send one. 1.x always can.
"""
from __future__ import annotations

from typing import Any

try:
    from mcp.server.mcpserver import Context
    from mcp.server.mcpserver import MCPServer as Server
    MCP2 = True
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import Context  # type: ignore[no-redef]
    from mcp.server.fastmcp import FastMCP as Server  # type: ignore[no-redef]
    MCP2 = False

__all__ = ["MCP2", "Context", "Server", "attr", "can_send_request", "client_params", "sdk_report", "server_kwargs", "tool_error"]


def _dist_version(name: str) -> str:
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version(name)
    except (PackageNotFoundError, ValueError):
        return "unknown"


def _major(v: str) -> int | str:
    try:
        return int(v.split(".")[0])
    except ValueError:
        return "unknown"


# Read when the server process loads this module, i.e. the versions it actually runs (the files on disk can change
# under a running server; sdk_report notes that).
_LOADED = {"fleetdeck": _dist_version("fleetdeck-mcp"), "mcp": _dist_version("mcp")}


def sdk_report() -> dict:
    """self_check → server: the fleetdeck and mcp SDK versions this process loaded, which compatibility path
    mcp_compat took, and the Python version. Versions come from the installed package metadata; "unknown" if absent."""
    import platform
    out = {
        "fleetdeck_version": _LOADED["fleetdeck"],
        "mcp_version": _LOADED["mcp"],
        "mcp_major": _major(_LOADED["mcp"]),
        "mcp_compat": "2.x (mcp.server.mcpserver.MCPServer)" if MCP2 else "1.x (mcp.server.fastmcp.FastMCP)",
        "python": platform.python_version(),
    }
    now = _dist_version("mcp")
    if now != _LOADED["mcp"]:
        out["mcp_installed_now"] = now
        out["note"] = "The installed mcp package changed after this server started; restart the server to load it."
    return out


def server_kwargs() -> dict:
    """Constructor arguments that exist only in 2.x: the server's own version in serverInfo (2.x reports an empty one
    by default; 1.x reports the mcp package's version and has no parameter for it)."""
    if not MCP2:
        return {}
    from importlib.metadata import PackageNotFoundError, version
    try:
        return {"version": version("fleetdeck-mcp")}
    except PackageNotFoundError:
        return {}


def tool_error(name: str, exc: BaseException) -> BaseException:
    """The exception a failed tool call should raise, with 1.x's client-visible text on both versions.

    1.x wraps any exception from a tool as ToolError("Error executing tool <name>: <message>"), so the client sees why
    a call was refused (fleetdeck's refusals are ValueError/PermissionError with instructions for the client). 2.x
    keeps that only for ToolError; anything else becomes UnexpectedToolError("Error executing tool <name>") and the
    message stays on the server. Turn that back into the 1.x ToolError text."""
    if not MCP2:
        return exc
    from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
    cause = exc.__cause__
    if type(exc) is UnexpectedToolError and cause is not None and not isinstance(cause, ToolError):
        new = ToolError(f"Error executing tool {name}: {cause}")
        new.__cause__ = cause
        return new
    return exc


def attr(obj: Any, snake: str, camel: str | None = None, default: Any = None) -> Any:
    """Read a protocol-type field under its 2.x (snake_case) or 1.x (camelCase) name."""
    if obj is None:
        return default
    if hasattr(obj, snake):
        return getattr(obj, snake)
    return getattr(obj, camel, default) if camel else default


def client_params(ctx: Any) -> Any:
    """The client's initialize params for this request, or None (no session, or not called through MCP)."""
    try:
        return ctx.session.client_params if ctx is not None else None
    except (AttributeError, ValueError, RuntimeError, LookupError):
        return None


def can_send_request(ctx: Any) -> bool:
    """Whether a server-initiated request (an elicitation form) can be sent for this call. 2.x: False on a
    2026-07-28 connection, which has no back-channel. 1.x sessions (and test stand-ins) have no such flag: True."""
    try:
        return bool(getattr(ctx.session, "can_send_request", True))
    except (AttributeError, ValueError, RuntimeError, LookupError):
        return True
