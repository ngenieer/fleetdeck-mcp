"""FLEETDECK_SESSION_SCOPE (ROADMAP §5): with "allowed_roots", the tools that read, list or message sessions only see
sessions whose working folder is inside the allowed roots — out-of-scope sessions are left out of lists and refused
by id; run_task(resume_session_id) and send_to_session follow the same rule. The default ("all") keeps today's
behaviour. No real claude, no real window: transcripts and the registry are fakes, delivery is stubbed.

    uv run pytest tests/test_session_scope.py
"""
import asyncio
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import types

TMP = Path(tempfile.mkdtemp(prefix="ccm-scope-")).resolve()
INSIDE, OUTSIDE = TMP / "home/Projects/app", TMP / "elsewhere/secret"
for d in ("projects/p", "projects/q", "reg", "state", INSIDE, OUTSIDE):
    (TMP / d).mkdir(parents=True, exist_ok=True)
(TMP / "home/Projects/link-out").symlink_to(OUTSIDE)  # inside the root by name, outside once resolved
os.environ.update(HOME=str(TMP / "home"), FLEETDECK_CWD=str(TMP / "home/Projects"),
                  FLEETDECK_ALLOWED_ROOTS=str(TMP / "home"), FLEETDECK_PROJECTS_DIR=str(TMP / "projects"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "reg"), FLEETDECK_STATE=str(TMP / "state"),
                  FLEETDECK_NO_FALLBACK="1", FLEETDECK_CONFIRM="client-approval")
for k in ("FLEETDECK_NOTIFY", "FLEETDECK_CLAUDE_BIN", "FLEETDECK_SESSION_SCOPE"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck import policy, state, tools  # noqa: E402
from fleetdeck.agents import base, claude, delivery  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run
REG: dict[str, dict] = {}


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


def session(cwd, folder="p", prompt="look at the code", answer="Done."):
    sid, t = str(uuid.uuid4()), time.time()
    recs = [{"type": "user", "message": {"role": "user", "content": prompt}, "timestamp": iso(t - 5), "cwd": str(cwd)},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": answer}]}, "timestamp": iso(t - 4)},
            {"type": "system", "subtype": "turn_duration", "timestamp": iso(t - 3)}]
    (TMP / f"projects/{folder}/{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    return sid


IN_SID = session(INSIDE, prompt="inside work")
OUT_SID = session(OUTSIDE, folder="q", prompt="outside secret work", answer="the secret answer")
LINK_SID = session(TMP / "home/Projects/link-out", prompt="through a symlink")


@pytest.fixture(autouse=True)
def fake_registry(monkeypatch):
    REG.clear()
    monkeypatch.setattr(claude, "_open_sessions_registry", lambda: {k: dict(v) for k, v in REG.items()})
    monkeypatch.delenv("FLEETDECK_SESSION_SCOPE", raising=False)


@pytest.fixture
def scoped(monkeypatch):
    monkeypatch.setenv("FLEETDECK_SESSION_SCOPE", "allowed_roots")


def window(sid, cwd, name):
    REG[sid] = {"pid": 1, "host": "tty", "window_name": name, "window_status": "idle", "window_waiting_for": None,
                "kind": "interactive", "window_cwd": str(cwd)}


def listed(**kw):
    return {r["session_id"] for r in tools.list_cli_sessions(limit=50, **kw)}


# ── the default: nothing changes ────────────────────────────────────────────────────────────────────────────────────

def test_default_scope_is_all_and_sees_everything():
    assert policy._session_scope() == "all"
    assert {IN_SID, OUT_SID, LINK_SID} <= listed()
    assert tools.read_cli_session(OUT_SID)["session_id"] == OUT_SID
    assert "reply_status" in tools.get_reply(OUT_SID, wait_seconds=0)  # answered, not refused


# ── lists leave out-of-scope sessions out ───────────────────────────────────────────────────────────────────────────

def test_list_cli_sessions_only_in_scope(scoped):
    got = listed()
    assert IN_SID in got and OUT_SID not in got
    assert LINK_SID not in got, "a symlink inside a root that resolves outside it is out of scope"
    window(OUT_SID, OUTSIDE, "secret window")
    window(IN_SID, INSIDE, "app window")
    assert listed(open_only=True) == {IN_SID}


def test_limit_counts_only_in_scope_sessions(scoped):
    for _ in range(3):
        session(OUTSIDE, folder="q")  # newer than IN_SID, all out of scope
    one = tools.list_cli_sessions(limit=1)
    assert len(one) == 1 and one[0]["session_id"] == IN_SID, "newer out-of-scope sessions don't use up the limit"
    rows = tools.list_cli_sessions(limit=50)
    assert rows and all(policy._in_allowed_roots(r["cwd"]) for r in rows)


def test_deck_status_only_in_scope(scoped):
    window(IN_SID, INSIDE, "app window")
    window(OUT_SID, OUTSIDE, "secret window")
    d = tools.deck_status(include_recent_closed=20)
    ids = {r["session_id"] for r in d["windows"]}
    assert IN_SID in ids and OUT_SID not in ids and LINK_SID not in ids
    assert "secret window" not in json.dumps(d)


def test_deck_status_hides_out_of_scope_startup_windows(scoped):
    out_new, in_new = str(uuid.uuid4()), str(uuid.uuid4())
    state._opened_save(out_new, "outside first prompt", name="new outside", cwd=str(OUTSIDE))
    state._opened_save(in_new, "inside first prompt", name="new inside", cwd=str(INSIDE))
    ids = {r["session_id"] for r in tools.deck_status()["windows"]}
    assert in_new in ids and out_new not in ids
    # and get_reply on it is refused, even though it has neither a transcript nor a registration
    with pytest.raises(ValueError, match="outside the session scope"):
        tools.get_reply(out_new, wait_seconds=0)


# ── direct access by id is refused with a clear error ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("call", [
    lambda sid: tools.read_cli_session(sid),
    lambda sid: tools.cli_session_tools(sid),
    lambda sid: tools.get_reply(sid, wait_seconds=0),
], ids=["read_cli_session", "cli_session_tools", "get_reply"])
def test_direct_access_out_of_scope_is_refused(scoped, call):
    for sid in (OUT_SID, OUT_SID[:8], LINK_SID):
        with pytest.raises(ValueError, match="outside the session scope") as e:
            call(sid)
        assert str(OUTSIDE) not in str(e.value), "the refusal doesn't name the hidden folder"
        assert "FLEETDECK_SESSION_SCOPE=allowed_roots" in str(e.value)


def test_direct_access_in_scope_still_works(scoped):
    assert tools.read_cli_session(IN_SID)["session_id"] == IN_SID
    assert tools.cli_session_tools(IN_SID)["session_id"] == IN_SID
    assert "reply_status" in tools.get_reply(IN_SID[:8], wait_seconds=0)


def test_unknown_id_keeps_the_usual_error(scoped):
    with pytest.raises(ValueError, match="No transcript"):
        tools.read_cli_session(str(uuid.uuid4()))


def test_window_without_transcript_uses_the_registry_folder(scoped):
    sid = str(uuid.uuid4())
    window(sid, OUTSIDE, "fresh outside")
    assert claude.ADAPTER.session_cwd(sid) == str(OUTSIDE)
    with pytest.raises(ValueError, match="outside the session scope"):
        tools.get_reply(sid, wait_seconds=0)


def test_run_task_resume_out_of_scope_is_refused(scoped, monkeypatch):
    started = []
    monkeypatch.setattr(claude.ADAPTER, "run", lambda req: started.append(req))
    with pytest.raises(ValueError, match="outside the session scope"):
        tools.run_task("continue", cwd=str(INSIDE), resume_session_id=OUT_SID)
    assert not started, "nothing was started"


def test_unknown_scope_value_is_the_stricter_one(monkeypatch):
    monkeypatch.setenv("FLEETDECK_SESSION_SCOPE", "allowed-roots-typo")
    assert policy._session_scope() == "allowed_roots"
    assert OUT_SID not in listed()
    c = tools.self_check()["config"]["session_scope"]
    assert c["value"] == "allowed_roots" and c["from"] == "FLEETDECK_SESSION_SCOPE" and "unknown value" in c["note"]


def test_self_check_reports_scope():
    assert tools.self_check()["config"]["session_scope"] == {"value": "all", "from": "default"}
    os.environ["FLEETDECK_SESSION_SCOPE"] = "allowed_roots"
    try:
        assert tools.self_check()["config"]["session_scope"] == {"value": "allowed_roots",
                                                                 "from": "FLEETDECK_SESSION_SCOPE"}
    finally:
        del os.environ["FLEETDECK_SESSION_SCOPE"]


# ── send_to_session: the window list and the target follow the scope ────────────────────────────────────────────────

def _ctx():
    params = types.InitializeRequestParams(protocolVersion="2025-11-25", capabilities=types.ClientCapabilities(),
                                           clientInfo=types.Implementation(name="test", version="1"))
    return SimpleNamespace(session=SimpleNamespace(client_params=params))


@pytest.fixture
def two_windows(monkeypatch):
    opts = [{"sid": IN_SID, "window_name": "app", "window_cwd": str(INSIDE), "label": "app — tty · ~/Projects/app",
             "stable_label": "app — tty · ~/Projects/app"},
            {"sid": OUT_SID, "window_name": "secret", "window_cwd": str(OUTSIDE), "label": "secret — tty · /x",
             "stable_label": "secret — tty · /x"}]
    sent = []

    def fake_deliver(target, message, wait_seconds):
        sent.append(target.session_id)
        return base.Delivery(delivered=False, stage="not_seen", via="socket", extra={"delivered": False})
    monkeypatch.setattr(tools, "_window_options", lambda: [dict(o) for o in opts])
    monkeypatch.setattr(policy, "_form_elicitation_supported", lambda ctx: False)
    monkeypatch.setattr(state, "CONFIRM_MODE", "client-approval")
    monkeypatch.setattr(delivery, "deliver", fake_deliver)
    return SimpleNamespace(opts=opts, sent=sent)


def send(o):
    return asyncio.run(tools.send_to_session("hello", _ctx(), target=o["sid"], target_label=o["label"],
                                             wait_reply_seconds=0))


def test_send_out_of_scope_target_is_refused(scoped, two_windows):
    with pytest.raises(ValueError, match="outside the session scope"):
        send(two_windows.opts[1])
    assert not two_windows.sent
    assert send(two_windows.opts[0])["sent"] is True and two_windows.sent == [IN_SID]


def test_send_default_scope_reaches_any_window(two_windows):
    assert send(two_windows.opts[1])["sent"] is True and two_windows.sent == [OUT_SID]


def test_send_with_no_window_in_scope(scoped, two_windows, monkeypatch):
    monkeypatch.setattr(tools, "_window_options", lambda: [dict(two_windows.opts[1])])
    with pytest.raises(ValueError, match="No open Claude Code window is inside the session scope"):
        asyncio.run(tools.send_to_session("hello", _ctx(), wait_reply_seconds=0))
