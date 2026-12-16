"""The agent adapter interface (docs/adapters.md §2, step 2 of §7): the Claude adapter satisfies the Protocol, the
registry hands it out, its wrappers map today's results onto the common shapes, and the tool layer's window list is
built from the adapter's sessions. No real claude runs (FLEETDECK_CLAUDE_BIN is a fake script).

    uv run pytest tests/test_adapter_interface.py
"""
import dataclasses
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-adapter-")).resolve()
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
from fleetdeck.agents import base, claude, registry  # noqa: E402

A = claude.ADAPTER
OPEN: dict[str, dict] = {}


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    # set again here: other test files change os.environ when pytest imports them, and the real claude must never run
    monkeypatch.setenv("FLEETDECK_CLAUDE_BIN", str(FAKE))
    assert claude._claude_bin() == str(FAKE)
    OPEN.clear()
    monkeypatch.setattr(claude, "_open_sessions_registry", lambda: {k: dict(v) for k, v in OPEN.items()})


def iso(t=None):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t or time.time())) + ".000Z"


def transcript(sid, prompt="fix the tests", answer="Done."):
    recs = [{"type": "user", "message": {"role": "user", "content": prompt}, "timestamp": iso(), "cwd": str(TMP)},
            {"type": "assistant", "message": {"content": [
                {"type": "text", "text": answer},
                {"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q"}}]}, "timestamp": iso()},
            {"type": "system", "subtype": "turn_duration", "timestamp": iso()}]
    (TMP / f"projects/p/{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))


def window(sid, name="api", status="idle", **kw):
    OPEN[sid] = {"pid": 4242, "host": "Ptyxis terminal", "window_name": name, "window_status": status,
                 "window_waiting_for": None, "kind": "interactive", "window_cwd": str(TMP), **kw}


# ── the interface itself ────────────────────────────────────────────────────────────────────────────────────────────

def test_claude_adapter_satisfies_the_protocol():
    assert isinstance(A, base.AgentAdapter)
    assert A.name == "claude" and A.interface_version == base.INTERFACE_VERSION == 1
    assert registry.get() is A and registry.get("claude") is A and registry.names() == ["claude"]


def test_registry_refuses_unknown_agent_and_unknown_interface_version(monkeypatch):
    with pytest.raises(ValueError, match="Unknown agent 'codex'"):
        registry.get("codex")

    class Future:
        name, interface_version = "claude", 2
    monkeypatch.setitem(registry._ADAPTERS, "claude", Future())
    with pytest.raises(ValueError, match="interface version 2"):
        registry.get("claude")


def test_errors_are_value_errors_so_tool_texts_stay_the_same():
    for e in (base.AgentUnsupported("x", "y"), base.SessionNotFound("a"), base.SessionNotReady("a"),
              base.FormatChanged("a"), base.PolicyRefused("a"), base.DeliveryUnsafe("a"), base.AgentError("a")):
        assert isinstance(e, base.AdapterError) and isinstance(e, ValueError)
    assert str(base.AgentUnsupported("codex", "deliver")) == "The codex agent can't do this: deliver"


def test_shapes_are_frozen():
    s = base.Session(agent="claude", session_id="x")
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.name = "y"  # type: ignore[misc]


def test_capabilities():
    c = A.capabilities()
    assert c.discover_open and c.read and c.deliver == "native" and c.deliver_confirmed and c.run and c.close
    assert base.PermissionLevel.PLAN in c.permission_levels and "bypass" not in {p.value for p in base.PermissionLevel}
    assert c.formats["transcript"] == "private" and c.formats["send_message"] == "official"


# ── the wrappers ────────────────────────────────────────────────────────────────────────────────────────────────────

def test_discover_open_windows():
    sid = str(uuid.uuid4())
    transcript(sid, prompt="refactor the parser")
    window(sid, name="parser", status="busy")
    [s] = A.discover(open_only=True, limit=10)
    assert (s.agent, s.session_id, s.name, s.status, s.host, s.pid, s.open) == \
        ("claude", sid, "parser", "busy", "Ptyxis terminal", 4242, True)
    assert s.last_prompt == "refactor the parser" and s.extra["latest_input"]["kind"] == "typed"
    assert s.extra["kind"] == "interactive"


def test_discover_all_adds_closed_sessions_and_respects_limit():
    open_sid, closed = str(uuid.uuid4()), str(uuid.uuid4())
    transcript(open_sid)
    transcript(closed, prompt="old work")
    window(open_sid)
    got = {s.session_id: s for s in A.discover(open_only=False, limit=50)}
    assert got[open_sid].open and not got[closed].open and got[closed].last_prompt == "old work"
    assert len(A.discover(open_only=False, limit=1)) == 1


def test_read_maps_items_and_unknown_session_is_not_found():
    sid = str(uuid.uuid4())
    transcript(sid, prompt="hello", answer="hi there")
    t = A.read(sid, last=10, include_tools=False)
    assert [(i.role, i.text) for i in t.items] == [("user", "hello"), ("assistant", "hi there"), ("tool", "Bash: pytest -q")]
    assert t.session.session_id == sid and not t.truncated and t.format_warning is None
    assert A.read(sid, last=1, include_tools=False).truncated
    with pytest.raises(base.SessionNotFound):
        A.read(str(uuid.uuid4()), last=5, include_tools=False)


def test_await_reply_maps_the_reply():
    sid = str(uuid.uuid4())
    transcript(sid, prompt="ping", answer="PONG")
    window(sid)
    r = A.await_reply(sid, base.ReplyAnchor(typed="ping"), timeout=1)
    assert r.status == "done" and r.text == "PONG"


def test_run_status_and_cancel_through_the_adapter(monkeypatch):
    h = A.run(base.RunRequest(prompt="hi", cwd=str(TMP)))
    deadline = time.time() + 10
    while (st := A.task_status(h)).status == "running" and time.time() < deadline:
        time.sleep(0.05)
    assert (st.status, st.result, st.session_id, st.duration_s, st.cost_usd) == ("done", "PONG", "s-1", 2, 0.01)
    assert A.task_status(base.TaskHandle("0101-000000-abcdef")).status == "lost"  # no such task

    monkeypatch.setenv("FAKE_SLEEP", "30")
    slow = A.run(base.RunRequest(prompt="slow", cwd=str(TMP)))
    assert A.task_status(slow).status == "running"
    assert A.cancel(slow).status == "cancelled"


def test_run_refuses_abstract_permission_until_step_3():
    with pytest.raises(base.AgentUnsupported, match="step 3"):
        A.run(base.RunRequest(prompt="hi", cwd=str(TMP), permission=base.PermissionLevel.EDIT))


class FakePort:
    """A TerminalPort that starts nothing and reports a tab."""
    def __init__(self):
        self.calls = []

    def open(self, argv, *, cwd, name, session_id):
        self.calls.append((list(argv), cwd, name, session_id))
        return {"adapter": "fake", "argv": ["fake-term", "--", *argv], "terminal": "fake-term", "as_tab": True,
                "was_running": True, "launch": "direct", "layout": None, "tmux_target": None}


def test_launch_builds_the_claude_command_and_opens_it_through_the_port():
    port = FakePort()
    ln = A.launch(base.LaunchRequest(prompt="hi", cwd=str(TMP), name="x", permission="plan", model="sonnet",
                                     remote_control=True, sender="peer", client="cli",
                                     extra={"settings": {"a": 1}, "settings_profile": "ops"}), port)
    argv, cwd, name, sid = port.calls[0]
    assert uuid.UUID(ln.session_id) and sid == ln.session_id and (cwd, name) == (str(TMP), "x")
    assert argv[1:5] == ["--session-id", sid, "--name", "x"]
    assert ["--permission-mode", "plan"] == argv[5:7] and ["--model", "sonnet"] == argv[7:9]
    assert "--remote-control=x" in argv and argv[argv.index("--settings") + 1] == '{"a":1}'
    assert argv[-2] == "--" and argv[-1].startswith("hi") and "(fleetdeck sender: peer · client: cli)" in argv[-1]
    assert ln.argv[0] == "fake-term" and ln.argv[-1] == "<prompt>" and "<settings:ops>" in ln.argv, "prompt and settings kept out of the log argv"
    assert (ln.terminal_adapter, ln.opened_as) == ("fake", "tab")
    assert ln.extra["remote_control"] is True and ln.extra["sender"] == {"sender": "peer", "client": "cli"}
    assert ln.extra["terminal"]["launch"] == "direct" and ln.extra["window_mcp"] == "strict"


def test_launch_refuses_abstract_permission_until_step_3():
    with pytest.raises(base.AgentUnsupported, match="step 3"):
        A.launch(base.LaunchRequest(prompt="hi", cwd=str(TMP), name="x", permission=base.PermissionLevel.EDIT), FakePort())


def test_deliver_and_close_need_an_open_window():
    with pytest.raises(base.SessionNotFound):
        A.deliver(str(uuid.uuid4()), base.Message(body="hi", msg_id="m"), timeout=1)
    with pytest.raises(base.SessionNotFound):
        A.close(str(uuid.uuid4()), force=False)


def test_deliver_maps_the_tool_result(monkeypatch):
    sid = str(uuid.uuid4())
    window(sid)
    seen = {}

    def fake_deliver(opt, message, wait_seconds):
        seen.update(opt=opt, message=message)
        return {"delivered": True, "via": "socket", "stage": "queued", "confirm_ms": 12, "fallback_reason": None,
                "note": "Queued in the receiving window"}
    monkeypatch.setattr(claude, "deliver", fake_deliver)
    d = A.deliver(sid, base.Message(body="hello", msg_id="m1"), timeout=3)
    assert seen["opt"]["sid"] == sid and seen["opt"]["window_name"] == "api" and seen["message"] == "hello"
    assert (d.delivered, d.via, d.stage, d.confirm_ms, d.notes) == (True, "socket", "queued", 12, ["Queued in the receiving window"])


def test_health():
    h = A.health()
    assert h.status in ("ok", "degraded", "broken", "unknown") and {"registry", "delivery", "cli_version"} <= set(h.parts)


# ── the tool layer uses the adapter for its window list ─────────────────────────────────────────────────────────────

def test_window_options_are_built_from_the_adapters_sessions(monkeypatch):
    sid = str(uuid.uuid4())
    transcript(sid, prompt="deploy the docs")
    window(sid, name="docs", status="waiting", window_waiting_for="permission prompt")
    [o] = tools._window_options()
    home = str(Path.home())
    assert o["sid"] == sid and o["window_waiting_for"] == "permission prompt" and o["kind"] == "interactive"
    assert o["stable_label"] == f"docs — Ptyxis terminal · {str(TMP).replace(home, '~')}"
    assert o["label"] == o["stable_label"] + " · last instruction “deploy the docs” · awaiting confirmation"
    assert o["last_prompt"] == "deploy the docs" and o["recent_display"] == "deploy the docs"

    class Stub:
        name, interface_version = "claude", 1

        def discover(self, *, open_only, limit):
            return [base.Session(agent="claude", session_id="s", name="stub", host="H", cwd="/x", open=True)] * 2
    monkeypatch.setitem(registry._ADAPTERS, "claude", Stub())
    assert [o["label"] for o in tools._window_options()] == ["stub — H · /x (#1)", "stub — H · /x (#2)"]


def test_for_session_routes_to_the_claude_adapter():
    # step 4: tools pick the adapter by session; Claude Code is the only one, so every id (even unknown) routes to it
    assert registry.for_session(str(uuid.uuid4())) is A
    assert registry.for_session(None) is A


def test_result_shapes_carry_extra():
    # step 4: the adapter's own keys ride in `extra` and the tool layer spreads them into its result
    for cls in (base.Transcript, base.Delivery, base.Reply, base.TaskStatus, base.Close, base.Session):
        assert "extra" in {f.name for f in dataclasses.fields(cls)}, cls
