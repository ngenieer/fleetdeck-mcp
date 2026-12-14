"""self_check's "client" block: what the connected MCP client declared at initialize (docs/grant-action.md, T9).
Built from fake initialize data; the snapshot test covers the real path through an MCP session.

    uv run pytest tests/test_client_report.py
"""
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import types

TMP = Path(tempfile.mkdtemp(prefix="ccm-client-")).resolve()
os.environ.update(FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_PROJECTS_DIR=str(TMP / "p"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "r"), FLEETDECK_NO_FALLBACK="1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fleetdeck import tools  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run


def _ctx(caps: types.ClientCapabilities, name="Claude Desktop", version="1.2.3", proto="2025-11-25"):
    params = types.InitializeRequestParams(protocolVersion=proto, capabilities=caps,
                                           clientInfo=types.Implementation(name=name, version=version))
    return SimpleNamespace(session=SimpleNamespace(client_params=params))


def test_no_context():
    r = tools._client_report(None)
    assert r["known"] is False and "note" in r


def test_context_without_session_data():
    assert tools._client_report(SimpleNamespace(session=SimpleNamespace(client_params=None)))["known"] is False
    assert tools._client_report(SimpleNamespace())["known"] is False, "no session attribute at all"


def test_no_elicitation_declared():
    caps = types.ClientCapabilities(roots=types.RootsCapability(listChanged=True))
    r = tools._client_report(_ctx(caps))
    assert r["known"] and r["name"] == "Claude Desktop" and r["version"] == "1.2.3" and r["protocol_version"] == "2025-11-25"
    assert r["capabilities"] == {"declared": ["roots"], "elicitation": None}
    assert r["form_elicitation"] is False


@pytest.mark.parametrize("elic, form, url", [
    (types.ElicitationCapability(), True, False),  # empty = form only (spec)
    (types.ElicitationCapability(form=types.FormElicitationCapability()), True, False),
    (types.ElicitationCapability(url=types.UrlElicitationCapability()), False, True),
    (types.ElicitationCapability(form=types.FormElicitationCapability(), url=types.UrlElicitationCapability()), True, True),
])
def test_elicitation_modes(elic, form, url):
    r = tools._client_report(_ctx(types.ClientCapabilities(elicitation=elic)))
    assert r["capabilities"]["elicitation"] == {"form": form, "url": url}
    assert "elicitation" in r["capabilities"]["declared"]
    assert r["form_elicitation"] is form, "agrees with the check send_to_session uses"


def test_self_check_includes_client_and_works_without_context():
    assert tools.self_check()["client"]["known"] is False
    caps = types.ClientCapabilities(elicitation=types.ElicitationCapability())
    assert tools.self_check(_ctx(caps))["client"]["capabilities"]["elicitation"] == {"form": True, "url": False}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
