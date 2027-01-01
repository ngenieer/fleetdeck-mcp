"""self_check → server: the fleetdeck / mcp SDK / Python versions the running server loaded (fleetdeck/mcp_compat.py)."""
import importlib.metadata as md
import os
import platform
import sys
import tempfile
from pathlib import Path

HOME = Path(tempfile.mkdtemp(prefix="fdserver-"))
os.environ.update({"HOME": str(HOME), "FLEETDECK_STATE": str(HOME / "state"), "FLEETDECK_APPROVAL_DESKTOP": "off"})
for _m in [m for m in sys.modules if m == "fleetdeck" or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fleetdeck import mcp_compat, tools  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run


def test_reports_the_loaded_versions_and_path():
    s = tools.self_check()["server"]
    mcp_v = md.version("mcp")
    assert s["mcp_version"] == mcp_v and s["mcp_major"] == int(mcp_v.split(".")[0])
    assert s["fleetdeck_version"] == md.version("fleetdeck-mcp")
    assert s["python"] == platform.python_version()
    assert s["mcp_compat"].startswith("2.x" if s["mcp_major"] >= 2 else "1.x")
    assert (s["mcp_major"] >= 2) is mcp_compat.MCP2
    assert "note" not in s and "mcp_installed_now" not in s


def test_unknown_when_metadata_is_missing(monkeypatch):
    monkeypatch.setattr(mcp_compat, "_LOADED", {"fleetdeck": "unknown", "mcp": "unknown"})
    monkeypatch.setattr(mcp_compat, "_dist_version", lambda name: "unknown")
    s = mcp_compat.sdk_report()
    assert s["fleetdeck_version"] == "unknown" and s["mcp_version"] == "unknown" and s["mcp_major"] == "unknown"
    assert s["mcp_compat"] in ("1.x (mcp.server.fastmcp.FastMCP)", "2.x (mcp.server.mcpserver.MCPServer)")


def test_notes_an_mcp_package_changed_on_disk(monkeypatch):
    monkeypatch.setattr(mcp_compat, "_dist_version", lambda name: "9.9.9")
    s = mcp_compat.sdk_report()
    assert s["mcp_installed_now"] == "9.9.9" and "restart" in s["note"]
    assert s["mcp_version"] != "9.9.9", "what the process loaded, not what is on disk now"
