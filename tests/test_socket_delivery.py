"""Direct inbox-socket delivery tests: wire format, path choice, fallback to the helper session, no duplicates.

    .venv/bin/python tests/test_socket_delivery.py

Never starts Claude Code and never writes to a real session socket: the socket write and the helper session are stubs
that append to a fake transcript, the way a receiving window would.
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ccm-sock-")).resolve()
for d in ("projects/p", "reg", "state", "home/Projects"):
    (TMP / d).mkdir(parents=True)
os.environ.update(
    HOME=str(TMP / "home"),
    FLEETDECK_CWD=str(TMP / "home/Projects"),
    FLEETDECK_PROJECTS_DIR=str(TMP / "projects"),
    FLEETDECK_REGISTRY_DIR=str(TMP / "reg"),
    FLEETDECK_STATE=str(TMP / "state"),
    FLEETDECK_NO_FALLBACK="1",
)
os.environ.pop("FLEETDECK_DELIVERY", None)
os.environ.pop("FLEETDECK_NOTIFY", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fleetdeck import tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run



def check(label, cond):
    assert cond, label


SID = "66666666-6666-6666-6666-666666666666"
F = TMP / f"projects/p/{SID}.jsonl"
SOCK = TMP / "inbox.sock"
listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
listener.bind(str(SOCK))  # a real socket file, never connected to (the send itself is stubbed)
listener.listen(1)  # listening, as a live window's inbox is (self_check reads /proc/net/unix)
REG = TMP / "reg/4242.json"
claude._proc_start = lambda pid: "777"


def registry(**over):
    d = {"pid": 4242, "sessionId": SID, "procStart": "777", "peerProtocol": 1, "name": "test window",
         "messagingSocketPath": str(SOCK), "status": "idle", "version": "2.1.345"}
    d.update(over)
    for k in [k for k, v in d.items() if v is None]:
        del d[k]
    REG.write_text(json.dumps(d))


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{int(time.time() * 1000) % 1000:03d}Z"


def transcript(permission_mode="default"):
    with open(F, "w") as f:
        f.write(json.dumps({"type": "permission-mode", "permissionMode": permission_mode}) + "\n")
        f.write(json.dumps({"type": "user", "timestamp": now_iso(), "message": {"content": "earlier"}}) + "\n")


def append(rec):
    with open(F, "a") as f:
        f.write(json.dumps(rec) + "\n")


def peer_record(body, msg_id=None, name="fleetdeck"):
    return {"type": "user", "isMeta": True, "timestamp": now_iso(), "message": {"content": "wrapped"},
            "origin": {"kind": "peer", "from": "unknown", "msg_id": msg_id, "name": name, "body": body}}


# stubs: receiving window behavior and the helper session
sock_calls, helper_calls = [], []
receiver = {"mode": "deliver", "delay": 0.0}


def fake_socket_send(path, line):
    sock_calls.append((path, line))
    msg = json.loads(line)
    body = msg["message"]["content"].split("\n", 1)[1].rsplit("\n</cross-session-message>", 1)[0]
    m = receiver["mode"]
    if m == "error":
        raise ConnectionRefusedError("refused")
    rec = (peer_record(body, msg["msg_id"]) if m in ("deliver", "late") else
           {"type": "queue-operation", "operation": "enqueue", "timestamp": now_iso(), "content": msg["message"]["content"]}
           if m == "queue" else None)
    if rec:
        if receiver["delay"]:
            threading.Timer(receiver["delay"], append, args=(rec,)).start()
        else:
            append(rec)


helper_drops = {"on": False}  # a receiver with crossSessionInbound=refuse drops the helper's message too


def fake_start(prompt, cwd, mode, tools, resume, model, extra=None):
    helper_calls.append(prompt)
    if helper_drops["on"]:
        return "helper-task"
    body = prompt.split("<body>\n", 1)[1].rsplit("\n</body>", 1)[0]
    append(peer_record(body, name="fleetdeck-helper"))
    return "helper-task"


claude._socket_send = fake_socket_send
claude._start = fake_start
claude._wait = lambda task_id, wait_seconds: {"status": "done", "result": "SENT"}
window_state = {"status": "idle", "waiting_for": None}
claude._window_state = lambda sid: (window_state["status"], window_state["waiting_for"])
claude._window_options = lambda: [{"window_name": "test window", "sid": SID}]
claude.SOCKET_CONFIRM_SECONDS = 0.3
OPT = {"sid": SID, "window_name": "test window", "host": "tty", "window_cwd": "/w", "window_status": "idle"}
MSG = "please summarize the diff" + claude.REPLY_NOTE


def run(mode="deliver", delay=0.0, perm="default", status="idle", env=None, **reg):
    sock_calls.clear()
    helper_calls.clear()
    receiver.update(mode=mode, delay=delay)
    window_state["status"] = status
    registry(**reg)
    transcript(perm)
    if env is None:
        os.environ.pop("FLEETDECK_DELIVERY", None)
    else:
        os.environ["FLEETDECK_DELIVERY"] = env
    return claude._deliver(OPT, MSG, 5)


# --- a receiver that refuses messages from other sessions -------------------------------------------------
def test_refusing_receiver():
    helper_drops["on"] = True
    try:
        r = run("drop")
    finally:
        helper_drops["on"] = False
    check("refusing receiver: socket then helper, reported undelivered with a note, not sent a third time",
          r["via"] == "socket→helper" and r["delivered"] is False and "crossSessionInbound" in r["undelivered_note"]
          and len(sock_calls) == 1 and len(helper_calls) == 1)
    r = run("deliver")
    check("no undelivered_note when delivery is confirmed", "undelivered_note" not in r)


# --- wire format ------------------------------------------------------------------------------------------
def test_wire_format():
    line = claude._peer_wire_line("hello\nworld", "id-1")
    msg = json.loads(line)
    check("one newline-terminated JSON line", line.endswith(b"\n") and line.count(b"\n") == 1)
    check("msgV 1 user message with msg_id and priority next",
          (msg["msgV"], msg["type"], msg["msg_id"], msg["priority"], msg["message"]["role"]) == (1, "user", "id-1", "next", "user"))
    check("sender is the fixed name fleetdeck, mode prompting",
          msg["message"]["content"].startswith('<cross-session-message from-name="fleetdeck" from-mode="prompting">\nhello\nworld\n'))
    check("no auth line, token or reply address", b"auth" not in line and b"token" not in line and "from" not in msg)
    check("non-ASCII text stays intact", json.loads(claude._peer_wire_line("한글 ✓", "x"))["message"]["content"].count("한글 ✓") == 1)
    try:
        claude._peer_wire_line("x </cross-session-message> y", "x")
        check("a body that would close the envelope is refused", False)
    except ValueError:
        check("a body that would close the envelope is refused", True)


# --- choosing the socket ----------------------------------------------------------------------------------
def test_choosing_the_socket():
    registry()
    check("socket path comes from the registry's messagingSocketPath", claude._socket_target(SID) == (str(SOCK), None))
    registry(peerProtocol=2)
    check("unknown peerProtocol → no socket", "peerProtocol" in claude._socket_target(SID)[1])
    registry(messagingSocketPath=None)
    check("no messagingSocketPath → no socket", "messagingSocketPath" in claude._socket_target(SID)[1])
    (TMP / "plain-file").write_text("")
    registry(messagingSocketPath=str(TMP / "plain-file"))
    check("a path that isn't a socket → no socket", "not a socket" in claude._socket_target(SID)[1])
    registry(messagingSocketPath=str(TMP / "gone.sock"))
    check("a missing socket → no socket", "doesn't exist" in claude._socket_target(SID)[1])
    registry(procStart="111")
    check("pid reuse (procStart mismatch) → no socket", "gone" in claude._socket_target(SID)[1])
    check("no session ID (registry fallback) → no socket", claude._socket_target(None)[0] is None)


# --- delivery paths -----------------------------------------------------------------------------------------
def test_delivery_paths():
    r = run("deliver")
    check("auto: socket delivery confirmed → via socket, helper not used",
          r["via"] == "socket" and r["delivered"] and r["exact_match"] and not helper_calls and len(sock_calls) == 1
          and r["fallback_reason"] is None and r["helper_status"] == "not_used" and r["helper_task_id"] is None)
    check("existing result keys are all still there",
          all(k in r for k in ("target_session_id", "target_window", "target_host", "target_cwd", "target_status_before",
                               "delivered", "helper_task_id", "helper_status", "helper_result", "delivered_at", "exact_match")))
    check("the socket written to is the registry's path", sock_calls[0][0] == str(SOCK))

    check("stage delivered", r["stage"] == "delivered")
    r = run("queue")
    check("busy receiver: the enqueue record counts as delivered (no fallback)",
          r["via"] == "socket" and r["delivered"] and not helper_calls and "Queued" in r["note"] and r["stage"] == "queued")

    r = run("drop")
    check("not confirmed → helper resends once: via socket→helper with the reason",
          r["via"] == "socket→helper" and len(helper_calls) == 1 and r["delivered"]
          and "not seen" in r["fallback_reason"] and r["helper_status"] == "done")

    r = run("late", delay=0.45)
    check("arrival just after the deadline is caught by the last look → no duplicate",
          r["via"] == "socket" and r["delivered"] and not helper_calls)

    r = run("error")
    check("socket write fails → helper, reason names the error",
          r["via"] == "socket→helper" and len(helper_calls) == 1 and "ConnectionRefusedError" in r["fallback_reason"])

    r = run("drop", perm="bypassPermissions")
    check("bypassPermissions receiver, not confirmed → held, not resent",
          r["via"] == "socket" and not r["delivered"] and r["held_for_approval"] and not helper_calls
          and "bypassPermissions" in r["delivery_problem"] and r["stage"] == "held")

    r = run("drop", status="waiting")
    check("receiver waiting for a confirmation → held, not resent",
          r["via"] == "socket" and not r["delivered"] and r["held_for_approval"] and not helper_calls)

    r = run("deliver", peerProtocol=2)
    check("unknown peerProtocol → helper from the start, socket untouched",
          r["via"] == "helper" and not sock_calls and len(helper_calls) == 1 and "peerProtocol" in r["fallback_reason"])

    r = run("deliver", env="helper")
    check("FLEETDECK_DELIVERY=helper → helper only", r["via"] == "helper" and not sock_calls and len(helper_calls) == 1
          and r["fallback_reason"] is None)

    r = run("drop", env="socket")
    check("FLEETDECK_DELIVERY=socket (old name of direct), not confirmed → no helper",
          r["via"] == "socket" and not r["delivered"] and not helper_calls and r["stage"] == "not_seen")
    r = run("drop", env="direct")
    check("FLEETDECK_DELIVERY=direct, not confirmed → no helper", r["via"] == "socket" and not helper_calls)
    try:
        run("deliver", env="socket", peerProtocol=2)
        check("FLEETDECK_DELIVERY=socket with no usable socket → refused with the reason", False)
    except ValueError as e:
        check("FLEETDECK_DELIVERY=socket with no usable socket → refused with the reason",
              "peerProtocol" in str(e) and not helper_calls)
    r = run("deliver", env="bogus")
    check("an unknown FLEETDECK_DELIVERY value acts as auto", r["via"] == "socket")


# --- a brand-new window: no transcript until the first message arrives ------------------------------------------
def test_a_brand_new_window_no_transcript_until_the_first_message_arr():
    sock_calls.clear()
    helper_calls.clear()
    os.environ.pop("FLEETDECK_DELIVERY", None)
    registry()
    F.unlink()
    receiver.update(mode="deliver", delay=0.1)
    r = claude._deliver(OPT, MSG, 5)
    check("no transcript yet: the send still happens and is confirmed once the file appears",
          r["via"] == "socket" and r["delivered"] and not helper_calls)


# --- a message injected into a running turn (receiver busy) ---------------------------------------------------------
def test_a_message_injected_into_a_running_turn_receiver_busy():
    transcript()
    QBODY = "queued while busy" + claude.REPLY_NOTE
    append({"type": "attachment", "timestamp": now_iso(), "attachment": {
        "type": "queued_command", "prompt": "<cross-session-message ...>", "commandMode": "prompt",
        "origin": {"kind": "peer", "from": "unknown", "msg_id": "q-1", "name": "fleetdeck", "body": QBODY}}})
    append({"type": "assistant", "timestamp": now_iso(), "message": {"content": [{"type": "text", "text": "PONG-Q"}]}})
    append({"type": "system", "subtype": "turn_duration", "timestamp": now_iso()})
    check("_peer_origin recognizes the queued_command attachment",
          claude._peer_origin(json.loads(open(F).read().splitlines()[2]))["msg_id"] == "q-1")
    check("socket confirmation accepts it", (claude._socket_confirm(F, QBODY, "q-1", 0) or {}).get("stage") == "delivered")
    check("helper-path delivery check accepts it", bool(claude._find_peer_delivery(F, QBODY, 0)))
    rs = claude._reply_scan(F, QBODY, 0)
    check("the reply to it is read", rs["found"] and rs["done"] and rs["reply"] == "PONG-Q")
    check("last_received shows it", claude._last_inputs(claude._read_tail(F, 1 << 20))["received"]["text"].startswith("queued while busy"))
    check("read_cli_session lists it as a peer message",
          any(i["role"] == "peer" and i["text"].startswith("queued") for i in tools.read_cli_session(SID)["items"]))


# --- self_check -----------------------------------------------------------------------------------------------
def test_self_check():
    os.environ.pop("FLEETDECK_DELIVERY", None)
    registry()
    claude._open_sessions_registry = lambda: {SID: {"window_name": "test window"}}
    full = tools.self_check()
    d = full["delivery"]
    sc = d["socket"]
    check("self_check reports delivery, with the inbox-socket details per open window under delivery.socket",
          d["status"] == "ok" and d["mode"] == "auto" and sc["socket_usable"] == 1 and sc["windows"][0]["peer_protocol"] == 1
          and sc["windows"][0]["version"] == "2.1.345" and "send_to_session" in d["affects"])
    check("effects take the adapter's neutral summary", full["effects"]["send_to_session"] == d["summary"]
          and "fallback" in d["summary"])
    check("the old section name points to the new one", "moved to delivery" in full["socket_delivery"])
    registry(peerProtocol=2)
    d = tools.self_check()["delivery"]
    check("self_check flags windows that will use the helper", d["socket"]["socket_usable"] == 0 and "unavailable" in d["status"]
          and "peerProtocol" in d["socket"]["windows"][0]["problem"])
    registry()

    listener.close()



# --- resilience: a broken socket (docs/adapters.md §3.1) ---------------------------------------------------------------
def _reset_history():
    claude._socket_history_file().unlink(missing_ok=True)


def test_listening_is_read_without_connecting():
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    path = str(TMP / "stale.sock")
    stale.bind(path)  # bound, never listening: what a crashed window can leave behind
    live = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    live.bind(str(TMP / "live.sock"))
    live.listen(1)
    try:
        check("a listening socket is seen in /proc/net/unix", claude._socket_listening(str(TMP / "live.sock")) is True)
        check("a bound but not listening socket isn't", claude._socket_listening(path) is False)
        check("an unknown path isn't", claude._socket_listening(str(TMP / "none.sock")) is False)
        registry(messagingSocketPath=path)
        claude._open_sessions_registry = lambda: {SID: {"window_name": "test window"}}
        sc = claude._socket_delivery_check()
        check("self_check: a stale socket file counts as unusable, with the reason",
              sc["socket_usable"] == 0 and "stale" in sc["windows"][0]["problem"] and "unavailable" in sc["status"])
    finally:
        stale.close()
        live.close()


def test_no_open_windows_is_reported_as_unknown():
    claude._open_sessions_registry = lambda: {}
    sc = claude._socket_delivery_check()
    check("no open window: can't check, said so", sc["status"].startswith("unknown") and sc["open_windows"] == 0)
    check("the affected tools are named", "send_to_session" in sc["affects"] and "run_task" in sc["affects"])


def test_a_changed_format_shows_as_suspect_and_send_still_works():
    _reset_history()
    claude._open_sessions_registry = lambda: {SID: {"window_name": "test window"}}
    r = run("deliver")
    check("a confirmed delivery is recorded", claude._socket_history()[-1]["outcome"] == "confirmed")
    check("format ok after a confirmed send", claude._socket_delivery_check()["format"].startswith("ok"))
    for _ in range(3):  # the receiver drops the line silently — what a format change looks like — the helper's copy arrives
        r = run("drop")
        check("each send still delivered, through the helper", r["delivered"] and r["via"] == "socket→helper")
    check("the result hints at a format change", "inbox format" in r["delivery_note"] and "2.1.345" in r["delivery_note"])
    sc = claude._socket_delivery_check()
    check("self_check: format suspect after 3 unconfirmed sends the helper delivered",
          sc["format"].startswith("suspect") and sc["status"].startswith("suspect") and sc["recent"]["unconfirmed"] == 3)
    check("the history holds no message text or path", "please summarize" not in claude._socket_history_file().read_text()
          and str(SOCK) not in claude._socket_history_file().read_text())
    sc_tools = tools.self_check()
    check("self_check effects say send_to_session goes through the helper", "helper" in sc_tools["effects"]["send_to_session"])
    run("deliver")
    check("one confirmed send clears the suspicion", claude._socket_delivery_check()["format"].startswith("ok"))
    _reset_history()


def test_a_write_failure_is_not_a_format_suspicion():
    _reset_history()
    for _ in range(3):
        run("error")
    sc = claude._socket_delivery_check()
    check("write failures are counted apart", sc["recent"]["write_failed"] == 3 and not sc["format"].startswith("suspect"))
    _reset_history()


def test_other_tools_never_touch_the_socket():
    def trap(*a, **k):
        raise AssertionError("socket touched")
    saved = {n: getattr(claude, n) for n in ("_socket_send", "_deliver_socket", "_peer_wire_line")}
    saved_opts = claude._window_options
    claude._window_options = lambda: [{"window_name": "test window", "sid": SID, "label": "test window — tty",
                                       "stable_label": "test window — tty"}]
    for n in saved:
        setattr(claude, n, trap)
    try:
        registry(peerProtocol=99, messagingSocketPath=str(TMP / "gone.sock"))  # a Claude Code that changed everything
        transcript()
        append({"type": "assistant", "timestamp": now_iso(), "message": {"content": [{"type": "text", "text": "hi"}]}})
        check("list_cli_sessions works", isinstance(tools.list_cli_sessions(), (dict, list)))
        check("read_cli_session works", "items" in tools.read_cli_session(SID))
        check("deck_status works", isinstance(tools.deck_status().get("windows"), list))
        r = claude._deliver(OPT, MSG, 5)
        check("send_to_session's delivery falls back to the helper with the socket reason",
              r["via"] == "helper" and r["delivered"] and "peerProtocol" in r["fallback_reason"])
    finally:
        for n, f in saved.items():
            setattr(claude, n, f)
        claude._window_options = saved_opts


def test_only_send_to_session_and_self_check_reach_the_socket():
    """Call graph over the package: which MCP tools can reach the socket primitives. Anything new here is a leak of
    the socket dependency out of the delivery path (docs/adapters.md §3.1)."""
    import ast
    pkg = Path(claude.__file__).resolve().parents[1]
    refs, tool_names = {}, set()
    for f in list(pkg.glob("*.py")) + list(pkg.glob("agents/*.py")):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | \
                        {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
                refs.setdefault(node.name, set()).update(names)
                if any("tool" in ast.unparse(d) for d in node.decorator_list):
                    tool_names.add(node.name)
    prims = {"_socket_send", "_deliver_socket", "_socket_target", "_peer_wire_line", "_socket_listening"}

    def reaches(fn, seen):
        if fn in prims:
            return True
        if fn in seen or fn not in refs:
            return False
        seen.add(fn)
        return any(reaches(n, seen) for n in refs[fn])
    hit = {t for t in tool_names if reaches(t, set())}
    check(f"socket reached only from send_to_session and self_check, got {sorted(hit)}",
          hit == {"send_to_session", "self_check"})
    check("the tool layer has no socket code of its own", not (prims & refs.get("send_to_session", set())))



def test_the_tool_layer_uses_only_the_delivery_seam():
    """docs/adapters.md §3.2: tools.py reaches delivery through fleetdeck/agents/delivery.py only."""
    src = Path(tools.__file__).read_text()
    for leak in ("claude._deliver", "_socket_delivery_check", "_socket_target", '"via") == "socket"', "socket_problem",
                 "socket_note", "claude._delivery_mode"):
        check(f"tools.py doesn't use {leak}", leak not in src)
    check("send_to_session goes through delivery.deliver", "delivery.deliver(" in src)
    os.environ["FLEETDECK_DELIVERY"] = "direct"
    try:
        check("direct mode summary", "only" in claude.delivery_health()["summary"] and claude._delivery_mode() == "direct")
        os.environ["FLEETDECK_DELIVERY"] = "socket"
        check("the old value socket still means direct", claude._delivery_mode() == "direct")
    finally:
        os.environ.pop("FLEETDECK_DELIVERY", None)


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
