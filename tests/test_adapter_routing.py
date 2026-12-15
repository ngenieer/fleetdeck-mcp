"""Step 4 of docs/adapters.md §7: the tools reach the Claude code only through the agent adapter, with results
unchanged. Two kinds of checks:

- reach: a test that replaces a Claude function (monkeypatch on `claude.<name>`) still changes what the tool does —
  shown by a stub that raises, which must surface from the tool;
- off the usual path: the branches the snapshot doesn't see (ListAgents fallback rows, error texts, helper delivery,
  held / queued, …) keep their result keys.

No real claude runs (FLEETDECK_CLAUDE_BIN is a fake script); no window opens.

    uv run pytest tests/test_adapter_routing.py
"""
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-routing-")).resolve()
for d in ("projects/p", "reg", "state", "home/Projects"):
    (TMP / d).mkdir(parents=True)
FAKE = TMP / "fake-claude"
FAKE.write_text("#!/bin/sh\nsleep \"${FAKE_SLEEP:-0}\"\n"
                "printf '{\"result\": \"PONG\", \"is_error\": false, \"session_id\": \"s-1\", \"num_turns\": 1, "
                "\"duration_ms\": 2000, \"total_cost_usd\": 0.01}'\n")
FAKE.chmod(0o755)
os.environ.update(HOME=str(TMP / "home"), FLEETDECK_CWD=str(TMP / "home/Projects"),
                  FLEETDECK_ALLOWED_ROOTS=str(TMP), FLEETDECK_PROJECTS_DIR=str(TMP / "projects"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "reg"), FLEETDECK_STATE=str(TMP / "state"),
                  FLEETDECK_NO_FALLBACK="1", FLEETDECK_CLAUDE_BIN=str(FAKE))
os.environ.pop("FLEETDECK_NOTIFY", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck import tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

OPEN: dict[str, dict] = {}


class Boom(Exception):
    pass


def boom(*a, **kw):
    raise Boom("stub reached")


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    monkeypatch.setenv("FLEETDECK_CLAUDE_BIN", str(FAKE))
    OPEN.clear()
    monkeypatch.setattr(claude, "_open_sessions_registry", lambda: {k: dict(v) for k, v in OPEN.items()})
    monkeypatch.setitem(claude._FALLBACK_CACHE, "at", 0)
    monkeypatch.setitem(claude._FALLBACK_CACHE, "unmatched", [])


def iso(t=None):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t or time.time())) + ".000Z"


def transcript(sid, prompt="fix the tests", answer="Done.", extra=()):
    recs = [{"type": "user", "message": {"role": "user", "content": prompt}, "timestamp": iso(), "cwd": str(TMP)},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": answer}]}, "timestamp": iso()},
            {"type": "system", "subtype": "turn_duration", "timestamp": iso()}, *extra]
    (TMP / f"projects/p/{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    return sid


def window(sid, name="api", status="idle", **kw):
    OPEN[sid] = {"pid": 4242, "host": "Ptyxis terminal", "window_name": name, "window_status": status,
                 "window_waiting_for": None, "kind": "interactive", "window_cwd": str(TMP), **kw}


# ── reach: patches on the Claude module still apply through the adapter ─────────────────────────────────────────────

READ_REACH = [
    ("list_cli_sessions", "_summary", lambda sid: tools.list_cli_sessions()),
    ("list_cli_sessions", "_open_sessions_registry", lambda sid: tools.list_cli_sessions()),
    ("read_cli_session", "_transcript_items", lambda sid: tools.read_cli_session(sid)),
    ("read_cli_session", "_resolve_session", lambda sid: tools.read_cli_session(sid)),
    ("cli_session_tools", "_session_toolset", lambda sid: tools.cli_session_tools(sid)),
]


@pytest.mark.parametrize("tool,name,call", READ_REACH, ids=[f"{t}-{n}" for t, n, _ in READ_REACH])
def test_read_tools_reach_patched_claude_functions(monkeypatch, tool, name, call):
    sid = transcript(str(uuid.uuid4()))
    call(sid)  # works unpatched
    monkeypatch.setattr(claude, name, boom)
    with pytest.raises(Boom):
        call(sid)


# ── off the usual path ─────────────────────────────────────────────────────────────────────────────────────────────

def test_list_fallback_rows_keep_their_keys(monkeypatch):
    transcript(str(uuid.uuid4()))
    u = {"window_name": "lost", "host": "Ptyxis terminal", "window_cwd": str(TMP), "open_source": "list_agents"}
    monkeypatch.setitem(claude._FALLBACK_CACHE, "at", time.time())
    monkeypatch.setitem(claude._FALLBACK_CACHE, "unmatched", [u])
    rows = tools.list_cli_sessions()
    assert list(rows[-1]) == ["session_id", "open", "window_name", "host", "window_cwd", "open_source", "note"]
    assert rows[-1]["session_id"] is None and rows[-1]["open"] is True and "official list" in rows[-1]["note"]
    monkeypatch.setitem(claude._FALLBACK_CACHE, "at", time.time() - 60)  # stale: not listed
    assert all(r["session_id"] for r in tools.list_cli_sessions())


def test_list_open_window_gets_target_label_last():
    sid = transcript(str(uuid.uuid4()))
    window(sid)
    [row] = tools.list_cli_sessions(open_only=True)
    assert row["session_id"] == sid and list(row)[-1] == "target_label" and row["target_label"].startswith("api — ")


def test_list_with_no_projects_dir(monkeypatch):
    monkeypatch.setattr(claude, "PROJECTS_DIR", TMP / "nowhere")
    assert tools.list_cli_sessions() == []


def test_read_errors_keep_their_text():
    with pytest.raises(ValueError, match=r"^No transcript for session 'deadbeef'"):
        tools.read_cli_session("deadbeef")
    sid = str(uuid.uuid4())
    (TMP / f"projects/p/{sid}.jsonl").write_text("".join(
        json.dumps({"type": "human_turn", "msg": {"body": "x"}, "timestamp": iso()}) + "\n" for _ in range(30)))
    with pytest.raises(ValueError, match=r"^Could not recognize the transcript format"):
        tools.read_cli_session(sid)
    with pytest.raises(ValueError, match=r"^No transcript for session"):
        tools.cli_session_tools("deadbeef")


def test_read_result_keys():
    sid = transcript(str(uuid.uuid4()))
    r = tools.read_cli_session(sid, last_n=1)
    assert list(r)[-3:] == ["state_hint", "items", "items_total_in_window"]
    assert r["session_id"] == sid and r["state_hint"] == "waiting_for_user" and r["items_total_in_window"] == 2
    assert [i["role"] for i in r["items"]] == ["claude"]
    t = tools.cli_session_tools(sid)
    assert list(t) == ["session_id", "title", "cwd", "open", "host", "recorded_at", "mcp_server_count", "mcp_servers",
                       "builtin_tools", "failed_mcp_servers", "pending_mcp_servers"]
