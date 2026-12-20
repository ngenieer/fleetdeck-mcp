"""Step 4 of docs/adapters.md §7: the tools reach the Claude code only through the agent adapter, with results
unchanged. Two kinds of checks:

- reach: a test that replaces a Claude function (monkeypatch on `claude.<name>`) still changes what the tool does —
  shown by a stub that raises, which must surface from the tool;
Patch only the modules imported at the top of this file: other test files import fresh copies of the server
modules, and a patch on one of those misses (12-16: CONFIRM_MODE patched that way let send_to_session show the
real desktop dialog).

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
ENV = dict(os.environ)  # restored by conftest while this file's tests run
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck import notify, policy, state, tools  # noqa: E402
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


# ── send_to_session / get_reply ─────────────────────────────────────────────────────────────────────────────────────

def _ctx(name="claude-ai"):
    from types import SimpleNamespace

    from mcp import types
    params = types.InitializeRequestParams(protocolVersion="2025-11-25", capabilities=types.ClientCapabilities(),
                                           clientInfo=types.Implementation(name=name, version="1"))
    return SimpleNamespace(session=SimpleNamespace(client_params=params))


@pytest.fixture
def sendable(monkeypatch):
    # this file's own copies of the modules (later test files import fresh ones; a patch on those would miss)
    monkeypatch.setattr(policy, "_form_elicitation_supported", lambda ctx: False)
    monkeypatch.setattr(state, "CONFIRM_MODE", "client-approval")
    monkeypatch.setattr(claude, "_registry_entry", lambda sid: {"pid": 4242, "version": "2.1.347"})
    monkeypatch.setattr(claude, "_socket_record", lambda *a, **kw: None)


def send(sid, msg="check the build", wait_reply=0, **kw):
    import asyncio
    label = next(o["label"] for o in tools._window_options() if o["sid"] == sid)
    return asyncio.run(tools.send_to_session(msg, _ctx(), target=sid, target_label=label, wait_seconds=1,
                                             wait_reply_seconds=wait_reply, notify=False, **kw))


TOOL_KEYS = ["sent", "confirmed", "chosen_by_user", "suggested", "changed_from_suggestion", "sender"]
TARGET_KEYS = ["target_session_id", "target_window", "target_host", "target_cwd", "target_status_before"]
HELPER_KEYS = ["delivered", "helper_task_id", "helper_status", "helper_result"]


def test_send_held_on_the_socket(monkeypatch, sendable):
    sid = transcript(str(uuid.uuid4()))
    window(sid)
    monkeypatch.setattr(claude, "_socket_target", lambda sid: ("/x.sock", None))
    monkeypatch.setattr(claude, "_deliver_socket", lambda sid, path, msg: {
        "ok": False, "retry_safe": False, "held": True, "reason": "held for approval", "msg_id": "m1", "hit": None})
    r = send(sid)
    assert list(r) == TARGET_KEYS + HELPER_KEYS + ["via", "fallback_reason", "msg_id", "stage", "delivery_problem",
                                                   "note", "held_for_approval"] + TOOL_KEYS
    assert (r["via"], r["stage"], r["held_for_approval"], r["delivered"]) == ("socket", "held", True, False)


def test_send_queued_then_reply_still_working(monkeypatch, sendable):
    sid = transcript(str(uuid.uuid4()))
    window(sid, status="busy")
    monkeypatch.setattr(claude, "_socket_target", lambda sid: ("/x.sock", None))
    monkeypatch.setattr(claude, "_deliver_socket", lambda sid, path, msg: {
        "ok": True, "retry_safe": True, "held": False, "reason": None, "msg_id": "m1", "confirm_ms": 9,
        "hit": {"exact": True, "at": "now", "stage": "queued"}})
    monkeypatch.setattr(claude, "_wait_reply", lambda *a, **kw: {"reply_status": "message_not_found"})
    r = send(sid, wait_reply=1)
    assert r["target_status_before"] == "busy" and "busy_note" in r  # the window's status as the person saw it
    assert (r["stage"], r["reply_status"]) == ("queued", "still_working") and "queued" in r["reply_note"]
    assert list(r) == TARGET_KEYS + ["busy_note"] + HELPER_KEYS + [
        "delivered_at", "exact_match", "via", "fallback_reason", "msg_id", "stage", "confirm_ms", "note", "reply_status",
        "reply_note"] + TOOL_KEYS


def test_send_through_the_helper(monkeypatch, sendable):
    sid = transcript(str(uuid.uuid4()))
    window(sid)
    monkeypatch.setenv("FLEETDECK_DELIVERY", "helper")
    monkeypatch.setattr(claude, "_start", lambda *a, **kw: "0101-000000-helper")
    monkeypatch.setattr(claude, "_wait", lambda tid, w: {"task_id": tid, "status": "failed", "error": "no window"})
    r = send(sid)
    assert (r["via"], r["helper_task_id"], r["helper_status"], r["stage"]) == ("helper", "0101-000000-helper", "failed",
                                                                               "not_seen")
    assert list(r)[:len(TARGET_KEYS) + len(HELPER_KEYS)] == TARGET_KEYS + HELPER_KEYS


SEND_REACH = ["deliver", "_wait_reply", "_recent_senders", "_sender_line", "_clean_label"]


@pytest.mark.parametrize("name", SEND_REACH)
def test_send_reaches_patched_claude_functions(monkeypatch, sendable, name):
    sid = transcript(str(uuid.uuid4()))
    window(sid)
    monkeypatch.setattr(claude, "deliver", lambda opt, msg, w: {"delivered": True, "via": "socket", "stage": "delivered"})
    monkeypatch.setattr(claude, "_wait_reply", lambda *a, **kw: {"reply_status": "done", "reply": "ok"})
    assert send(sid, wait_reply=1)["reply_status"] == "done"
    monkeypatch.setattr(claude, name, boom)
    with pytest.raises(Boom):
        send(sid, wait_reply=1)


def test_get_reply_branches(monkeypatch):
    sid = transcript(str(uuid.uuid4()))
    assert tools.get_reply(sid, wait_seconds=0) == {"cli_session_id": sid, "reply_status": "message_not_found"}
    fresh = str(uuid.uuid4())  # opened by fleetdeck, registered, no transcript yet
    window(fresh)
    monkeypatch.setattr(state, "_opened_load", lambda: {fresh: {"prompt": "hi", "cwd": str(TMP), "at": time.time()}})
    r = tools.get_reply(fresh, wait_seconds=0)
    assert list(r) == ["cli_session_id", "reply_status", "answering", "reply_note"] and r["reply_status"] == "still_working"
    with pytest.raises(ValueError, match="No transcript for session"):
        tools.get_reply("deadbeef", wait_seconds=0)


@pytest.mark.parametrize("name", ["_reply_scan", "_wait_reply", "_transcript_when_ready", "_session_id"])
def test_get_reply_reaches_patched_claude_functions(monkeypatch, name):
    sid = transcript(str(uuid.uuid4()), extra=[{"type": "user", "isMeta": True, "timestamp": iso(),
                                               "message": {"content": "ping"},
                                               "origin": {"kind": "peer", "name": "x", "body": "ping"}}])
    tools.get_reply(sid, wait_seconds=0)
    monkeypatch.setattr(claude, name, boom)
    with pytest.raises(Boom):
        tools.get_reply(sid, wait_seconds=0)


# ── deck_status / close_cli_window ──────────────────────────────────────────────────────────────────────────────────

DECK_KEYS = ["session_id", "window_name", "host", "cwd", "state", "waiting_for", "last_instruction", "instruction_from",
             "from_session", "instruction_sender", "since_instruction_s", "reply_first_line", "remote_control",
             "fleetdeck_watch"]


def test_deck_rows_open_waiting_closed_and_no_transcript(monkeypatch):
    monkeypatch.setattr(claude, "_registry_entry", lambda sid: {"pid": 4242, "bridgeSessionId": "b"})
    a = transcript(str(uuid.uuid4()), prompt="deploy it")
    window(a, name="ops", status="waiting", window_waiting_for="permission prompt")
    fresh = str(uuid.uuid4())  # registered, no transcript yet
    window(fresh, name="new")
    gone = str(uuid.uuid4())  # closed: name from the transcript's own records
    transcript(gone, extra=[{"type": "custom-title", "customTitle": "old one"}])
    d = tools.deck_status(include_recent_closed=5)
    rows = {r["session_id"]: r for r in d["windows"]}
    assert list(rows[a]) == [*DECK_KEYS, "approve_in_window"] and rows[a]["state"] == "waiting_for_approval"
    assert rows[a]["approve_in_window"]["remote_control"] is True and "Code tab" in rows[a]["approve_in_window"]["note"]
    assert "approve_in_window" not in rows[fresh] and "approve_in_window" not in rows[gone]
    assert rows[a]["waiting_for"] == "permission prompt" and rows[a]["remote_control"] is True
    assert rows[a]["last_instruction"] == "deploy it" and rows[a]["instruction_from"] == "user"
    assert rows[fresh]["state"] == "idle" and rows[fresh]["last_instruction"] is None
    assert rows[gone]["state"] == "closed" and rows[gone]["window_name"] == "old one"
    assert rows[gone]["remote_control"] is False and rows[gone]["host"] is None
    assert list(d) == ["windows", "counts", "running_tasks", "needs_attention", "elapsed_ms"]
    assert d["needs_attention"] == ["ops"]


def test_deck_lists_running_tasks_but_not_helpers(monkeypatch):
    sts = {"0101-000001-aaaaaa": {"task_id": "0101-000001-aaaaaa", "status": "running", "prompt": "fix it",
                                  "cwd": "/w", "started_at": "t"},
           "0101-000002-bbbbbb": {"task_id": "0101-000002-bbbbbb", "status": "running",
                                  "prompt": claude._SEND_PROMPT.format(target="x", body="y"), "cwd": "/w"}}
    for tid in sts:
        (state.STATE_DIR / tid).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(claude, "_status", lambda tid: dict(sts.get(tid) or {"task_id": tid, "status": "done"}))
    tasks = tools.deck_status()["running_tasks"]
    assert [t["task_id"] for t in tasks] == ["0101-000001-aaaaaa"]
    assert list(tasks[0]) == ["task_id", "started_at", "cwd", "prompt", "fleetdeck_watch"]


@pytest.mark.parametrize("name", ["_deck_scan", "_registry_entry", "_open_sessions_registry", "_read_head", "_status"])
def test_deck_reaches_patched_claude_functions(monkeypatch, name):
    sid = transcript(str(uuid.uuid4()))
    window(sid)
    (state.STATE_DIR / "0101-000003-cccccc").mkdir(parents=True, exist_ok=True)
    gone = transcript(str(uuid.uuid4()))
    tools.deck_status(include_recent_closed=1)
    monkeypatch.setattr(claude, name, boom)
    with pytest.raises(Boom):
        tools.deck_status(include_recent_closed=1)
    assert gone


def close(sid, **kw):
    import asyncio
    label = next(o["label"] for o in tools._window_options() if o["sid"] == sid)
    return asyncio.run(tools.close_cli_window(_ctx(), target=sid, target_label=label, **kw))


def test_close_refusal_and_result_keys(monkeypatch, sendable):
    sid = transcript(str(uuid.uuid4()))
    window(sid)
    monkeypatch.setattr(claude, "_registry_entry", lambda s: {"pid": 4242, "procStart": "1", "status": "idle"})
    r = close(sid)  # not opened by fleetdeck
    assert list(r) == ["closed", "session_id", "window_name", "reason"] and r["closed"] is False
    monkeypatch.setattr(state, "_opened_load", lambda: {sid: {"prompt": "x", "cwd": str(TMP), "at": time.time()}})
    seen = {}

    def fake_close(opt, force):
        seen.update(opt=opt, force=force)
        return {"closed": True, "session_id": opt["sid"], "window_name": opt["window_name"], "method": "SIGTERM",
                "exit_ms": 5, "registry": "removed by Claude Code", "terminal": None, "resume": "claude --resume x"}
    monkeypatch.setattr(claude, "_close_window", fake_close)
    r = close(sid)
    assert seen["opt"]["sid"] == sid and seen["opt"]["window_name"] == "api" and seen["force"] is False
    assert list(r) == ["closed", "session_id", "window_name", "method", "exit_ms", "registry", "terminal", "resume",
                       "confirmed"]
    monkeypatch.setattr(claude, "_close_window", boom)
    with pytest.raises(Boom):
        close(sid)


# ── run_task / get_task / list_tasks / cancel_task ──────────────────────────────────────────────────────────────────

def test_task_tools_unknown_and_bad_ids():
    assert tools.get_task("0101-000000-ffffff") == {"task_id": "0101-000000-ffffff", "status": "unknown",
                                                     "error": "no such task"}
    assert tools.cancel_task("0101-000000-ffffff") == {"task_id": "0101-000000-ffffff", "status": "unknown"}
    with pytest.raises(ValueError, match="bad task_id"):
        tools.get_task("../etc")


def test_run_task_and_list_keep_their_keys(monkeypatch):
    monkeypatch.setattr(claude, "_wait", lambda tid, w: {"task_id": tid, "status": "running", "cwd": "/w"})
    r = tools.run_task("hi", cwd=str(TMP), wait_seconds=0, notify=False)
    assert list(r) == ["task_id", "status", "cwd"] and r["status"] == "running"
    monkeypatch.setattr(claude, "_status", lambda tid: {"task_id": tid, "status": "done", "result": "R", "error": None,
                                                        "prompt": "hi"})
    rows = tools.list_tasks(limit=50)
    assert rows and all(list(x) == ["task_id", "status", "prompt"] for x in rows)


@pytest.mark.parametrize("name,call", [
    ("_start", lambda: tools.run_task("hi", cwd=str(TMP), wait_seconds=0, notify=False)),
    ("_wait", lambda: tools.get_task("0101-000000-ffffff")),
    ("_status", lambda: tools.list_tasks()),
    ("_cancel", lambda: tools.cancel_task("0101-000000-ffffff")),
])
def test_task_tools_reach_patched_claude_functions(monkeypatch, name, call):
    (state.STATE_DIR / "0101-000004-dddddd").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(claude, name, boom)
    with pytest.raises(Boom):
        call()


# ── completion watches (notify) and self_check ──────────────────────────────────────────────────────────────────────

def _peer(body):
    return {"type": "user", "isMeta": True, "timestamp": iso(), "message": {"content": body},
            "origin": {"kind": "peer", "name": "x", "body": body}}


def _events(sid, body, deadline_s=0.3, typed=None):
    return list(notify._watch_window(sid, "send_to_session", "api", "ping", body, time.time() - 1, typed,
                                     time.time() + deadline_s, poll=0.05))


def test_watch_waiting_then_closed():
    sid = str(uuid.uuid4())
    (TMP / f"projects/p/{sid}.jsonl").write_text(json.dumps(_peer("ping")) + "\n")  # asked, no answer yet
    window(sid, status="waiting")
    gen = notify._watch_window(sid, "send_to_session", "api", "ping", "ping", time.time() - 1, None,
                               time.time() + 5, poll=0.05)
    first = next(gen)
    assert first["state"] == "waiting_for_user" and list(first) == ["source", "id", "window", "instruction", "state",
                                                                    "answer", "elapsed_s"]
    OPEN.clear()  # the window closes
    last = next(gen)
    assert last["state"] == "window_closed"


def test_watch_done_and_timeout():
    sid = transcript(str(uuid.uuid4()), extra=[_peer("ping"), {"type": "assistant", "timestamp": iso(), "message": {
        "content": [{"type": "text", "text": "pong"}]}}, {"type": "system", "subtype": "turn_duration",
                                                          "timestamp": iso()}])
    [ev] = _events(sid, "ping")
    assert (ev["state"], ev["ended_by"], ev["answer"]) == ("done", "turn_end", "pong")
    assert list(ev) == ["source", "id", "window", "instruction", "state", "ended_by", "answer", "elapsed_s"]
    [ev] = _events(sid, "never sent")
    assert ev["state"] == "timeout"


def test_watch_startup_prompt_notice(monkeypatch):
    sid = str(uuid.uuid4())  # opened by fleetdeck, never registered, no transcript
    monkeypatch.setattr(notify, "STARTUP_NOTICE_AFTER_S", 0)
    monkeypatch.setattr(claude, "_startup_prompt_view", lambda s, op, now=None: {"note": "answer the trust question",
                                                                                 "question": "trust?"})
    evs = _events(sid, None, typed="hi")
    assert evs[0]["state"] == "waiting_for_startup_prompt" and evs[0]["question"] == "trust?" and evs[-1]["state"] == "timeout"


@pytest.mark.parametrize("name", ["_reply_scan", "_resolve_session", "_open_sessions_registry"])
def test_watch_reaches_patched_claude_functions(monkeypatch, name):
    sid = transcript(str(uuid.uuid4()), extra=[_peer("ping")])
    window(sid)
    monkeypatch.setattr(claude, name, boom)
    with pytest.raises(Boom):
        _events(sid, "ping")


def test_task_watch_reaches_patched_claude_functions(monkeypatch):
    tid = tools.run_task("hi", cwd=str(TMP), wait_seconds=0, notify=False)["task_id"]
    [ev] = list(notify._watch_task(tid, time.time() + 10, poll=0.05))
    assert ev["state"] == "done" and ev["answer"] == "PONG" and ev["instruction"] == "hi"
    monkeypatch.setattr(claude, "_status", boom)
    with pytest.raises(Boom):
        list(notify._watch_task(tid, time.time() + 1, poll=0.05))
    monkeypatch.setattr(claude, "_task_dir", boom)
    with pytest.raises(Boom):
        list(notify._watch_task(tid, time.time() + 1, poll=0.05))


SELF_CHECK_HEAD = ["cli_version", "known_good_version", "cli_version_changed", "claude_binary", "claude_binary_path",
                   "registry", "transcripts", "desktop_sessions_dir", "default_cwd"]


def test_self_check_keeps_its_keys_and_reaches_patched_functions(monkeypatch):
    transcript(str(uuid.uuid4()))
    r = tools.self_check()
    assert list(r)[:len(SELF_CHECK_HEAD)] == SELF_CHECK_HEAD and r["transcripts"]["status"] == "ok"
    for name in ("_registry_health", "_transcript_check", "_cli_version", "_claude_bin_source"):
        with monkeypatch.context() as m:
            m.setattr(claude, name, boom)
            with pytest.raises(Boom):
                tools.self_check()
