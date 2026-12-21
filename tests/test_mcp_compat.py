"""fleetdeck on mcp 1.x and 2.x (fleetdeck/mcp_compat.py): what differs between the two and is handled there.
The whole suite runs on both (CI matrix); these tests pin the compatibility points themselves."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import types

HOME = Path(tempfile.mkdtemp(prefix="fdcompat-"))
os.environ.update({"HOME": str(HOME), "FLEETDECK_STATE": str(HOME / "state"), "FLEETDECK_APPROVAL_DESKTOP": "off"})
for _m in [m for m in sys.modules if m == "fleetdeck" or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fleetdeck import mcp_compat, policy, tools  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run


def _params(proto="2025-11-25"):
    return types.InitializeRequestParams(protocolVersion=proto, capabilities=types.ClientCapabilities(
        elicitation=types.ElicitationCapability()), clientInfo=types.Implementation(name="c", version="1"))


def test_server_class_matches_the_installed_major():
    import importlib.metadata as md
    major = int(md.version("mcp").split(".")[0])
    assert mcp_compat.MCP2 is (major >= 2)
    assert isinstance(tools.mcp, mcp_compat.Server)
    assert tools.mcp.name == "fleetdeck"


def test_attr_reads_either_spelling():
    p = _params()
    assert mcp_compat.attr(p, "protocol_version", "protocolVersion") == "2025-11-25"
    assert mcp_compat.attr(p, "client_info", "clientInfo").name == "c"
    assert mcp_compat.attr(None, "x", "y", default=3) == 3


def test_no_back_channel_means_no_form():
    """mcp 2.x on a 2026-07-28 connection refuses server-initiated requests (ctx.elicit would raise
    NoBackChannelError): the client then counts as unable to show a form, so the other confirmation paths are used."""
    yes = SimpleNamespace(session=SimpleNamespace(client_params=_params(), can_send_request=True))
    no = SimpleNamespace(session=SimpleNamespace(client_params=_params(), can_send_request=False))
    old = SimpleNamespace(session=SimpleNamespace(client_params=_params()))  # 1.x session: no such flag
    assert policy._form_elicitation_supported(yes) is True
    assert policy._form_elicitation_supported(old) is True
    assert policy._form_elicitation_supported(no) is False
    assert tools._client_report(no)["form_elicitation"] is False


def test_refusal_text_reaches_the_client():
    """A tool's ValueError reaches the client as 'Error executing tool <name>: <message>' on both versions
    (2.x alone would send only 'Error executing tool <name>')."""
    with pytest.raises(Exception, match=r"^Error executing tool open_cli_window: cwd \(working folder\) is missing"):
        asyncio.run(tools.mcp.call_tool("open_cli_window", {"prompt": "x"}))


@pytest.mark.skipif(not mcp_compat.MCP2, reason="mcp 2.x only")
def test_server_reports_fleetdeck_version_on_mcp2():
    import importlib.metadata as md
    assert mcp_compat.server_kwargs() == {"version": md.version("fleetdeck-mcp")}


@pytest.mark.skipif(not mcp_compat.MCP2, reason="mcp 2.x only")
def test_modern_connection_through_a_real_client():
    """A 2026-07-28 client (mcp 2.x Client, default mode) that declares form elicitation: calls work, and no form is
    offered, since that protocol has no server-initiated requests. With mode="legacy" (the 1.x handshake) it is."""
    import json

    from mcp.client import Client

    async def on_elicit(ctx, params):
        return types.ElicitResult(action="decline")

    async def run(**kw):
        async with Client(tools.mcp, elicitation_callback=on_elicit, **kw) as c:
            r = await c.call_tool("self_check", {})
        assert not r.is_error
        return json.loads(r.content[0].text)["client"]

    assert run_form(asyncio.run(run())) is False
    assert run_form(asyncio.run(run(mode="legacy"))) is True


def run_form(client: dict) -> bool:
    return client.get("form_elicitation", False)
