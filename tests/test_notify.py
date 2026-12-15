"""Completion-notification tests: completion detection, timeouts, and request building for every backend.

    .venv/bin/python tests/test_notify.py

No network and no Claude Code: HTTP and notify-send are replaced by stubs, transcripts and the window registry are fakes.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ccm-notify-")).resolve()
for d in ("projects/p", "reg", "state/tasks", "home/Projects"):
    (TMP / d).mkdir(parents=True)
os.environ.update(
    HOME=str(TMP / "home"),
    FLEETDECK_CWD=str(TMP / "home/Projects"),
    FLEETDECK_PROJECTS_DIR=str(TMP / "projects"),
    FLEETDECK_REGISTRY_DIR=str(TMP / "reg"),
    FLEETDECK_STATE=str(TMP / "state"),
    FLEETDECK_NO_FALLBACK="1",
)
NOTIFY_VARS = [k for k in os.environ if k.startswith("FLEETDECK_NOTIFY") or k.startswith(
    ("FLEETDECK_NTFY", "FLEETDECK_TELEGRAM", "FLEETDECK_WEBHOOK"))]
for k in NOTIFY_VARS:
    del os.environ[k]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fleetdeck import notify, policy, state, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run



def check(label, cond):
    assert cond, label


def set_env(**kw):
    for k in [k for k in os.environ if k.startswith(("FLEETDECK_NOTIFY", "FLEETDECK_NTFY",
                                                    "FLEETDECK_TELEGRAM", "FLEETDECK_WEBHOOK"))]:
        del os.environ[k]
    os.environ.update({f"FLEETDECK_{k}": v for k, v in kw.items()})


TS0 = time.time()


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


SID = "44444444-4444-4444-4444-444444444444"
F = TMP / f"projects/p/{SID}.jsonl"
BODY = "please run the tests" + claude.REPLY_NOTE


def write(*recs):
    with open(F, "w") as f:
        for r in recs:
            f.write(json.dumps(r) + "\n")


def append(*recs):
    with open(F, "a") as f:
        for r in recs:
            f.write(json.dumps(r) + "\n")


PEER = {"type": "user", "isMeta": True, "timestamp": iso(TS0 + 1), "cwd": "/x",
        "message": {"content": "wrapped"}, "origin": {"kind": "peer", "name": "other", "body": BODY}}
ANSWER = {"type": "assistant", "timestamp": iso(TS0 + 2),
          "message": {"content": [{"type": "text", "text": "All 42 tests passed.\nDetails follow."}]}}
TURN_END = {"type": "system", "subtype": "turn_duration", "timestamp": iso(TS0 + 3)}
TYPED_NEXT = {"type": "user", "timestamp": iso(TS0 + 4), "message": {"content": "stop, do something else"}}

registry: dict = {}
claude._open_sessions_registry = lambda: dict(registry)


def watch(deadline_in=5.0, typed=None, body=BODY):
    return notify._watch_window(SID, "send_to_session", "my window", "please run the tests", body,
                                TS0, typed, time.time() + deadline_in, poll=0.02)


# --- configuration -------------------------------------------------------------------------------
def test_configuration():
    set_env()
    cfg = notify._notify_config()
    check("no settings → no backends (feature off)", cfg["backends"] == [] and cfg["problems"] == [])
    check("feature off → _start_watch returns None and starts nothing",
          notify._start_watch("k", "run_task", lambda dl: iter(()), True) is None and not state._watches)
    set_env(NOTIFY="desktop, ntfy,telegram webhook,bogus", NTFY_TOPIC="t")
    cfg = notify._notify_config()
    check("backends are parsed from a comma/space list", cfg["backends"] == ["desktop", "ntfy"])
    check("missing settings and unknown names are reported, not fatal",
          any("telegram" in p for p in cfg["problems"]) and any("webhook" in p for p in cfg["problems"])
          and any("bogus" in p for p in cfg["problems"]))
    check("defaults: 1 h timeout, 20 watches, text included",
          (cfg["timeout"], cfg["max_watches"], cfg["include_text"]) == (3600, 20, True))
    set_env(NOTIFY="desktop", NOTIFY_TIMEOUT="120", NOTIFY_MAX_WATCHES="nope", NOTIFY_INCLUDE_TEXT="0")
    cfg = notify._notify_config()
    check("timeout/max/include_text are configurable; bad numbers fall back",
          (cfg["timeout"], cfg["max_watches"], cfg["include_text"]) == (120, 20, False))


# --- formatting ------------------------------------------------------------------------------------
def test_formatting():
    global ev  # read by a later test in this file
    ev = {"state": "done", "source": "send_to_session", "id": SID, "window": "my window",
          "instruction": "please run the tests " * 10, "answer": "\n\nAll 42 tests passed.\nDetails follow.", "elapsed_s": 125}
    title, body = notify._format_event(ev, True)
    check("title names the state and window", title == "Claude Code finished: my window")
    check("body has the instruction start, the answer's first line and the duration",
          body.startswith("Instruction: please run the tests") and "…" in body.splitlines()[0]
          and "Answer: All 42 tests passed." in body and "Details" not in body and "Took 2m 5s." in body)
    title, body = notify._format_event(ev, False)
    check("include_text=0 leaves out instruction and answer", "Instruction" not in body and "Answer" not in body)
    check("each state has its own wording",
          notify._format_event({**ev, "state": "failed", "answer": "boom"}, True)[1].count("Error: boom") == 1
          and "needs your confirmation" in notify._format_event({**ev, "state": "waiting_for_user"}, True)[0]
          and "was cancelled" in notify._format_event({**ev, "state": "cancelled"}, True)[0]
          and "Stopped watching" in notify._format_event({**ev, "state": "timeout"}, True)[1]
          and "typed in that window" in notify._format_event({**ev, "state": "interrupted"}, True)[1])


# --- request builders --------------------------------------------------------------------------------
def test_request_builders():
    global argv  # read by a later test in this file
    argv = notify._build_desktop("T", "B", "done")
    check("desktop: notify-send argv with title/body after --", argv[0] == "notify-send" and argv[-3:] == ["--", "T", "B"]
          and "--urgency=normal" in argv)
    check("desktop: waiting/failed are critical", "--urgency=critical" in notify._build_desktop("T", "B", "waiting_for_user"))

    env = {"FLEETDECK_NTFY_TOPIC": "my-topic"}
    r = notify._build_ntfy("Tïtle", "Bödy", "done", env)
    p = json.loads(r["body"])
    check("ntfy: JSON publish to https://ntfy.sh by default", r["url"] == "https://ntfy.sh"
          and p["topic"] == "my-topic" and p["title"] == "Tïtle" and p["message"] == "Bödy" and p["priority"] == 3)
    check("ntfy: no Authorization without a token", "Authorization" not in r["headers"])
    r = notify._build_ntfy("T", "B", "failed", {**env, "FLEETDECK_NTFY_URL": "https://ntfy.example.com/",
                                                "FLEETDECK_NTFY_TOKEN": "tk_secret"})
    check("ntfy: custom server, bearer token, higher priority for failures",
          r["url"] == "https://ntfy.example.com" and r["headers"]["Authorization"] == "Bearer tk_secret"
          and json.loads(r["body"])["priority"] == 4)
    check("ntfy: headers are plain ASCII (non-ASCII stays in the JSON body)",
          all(v.isascii() for v in notify._build_ntfy("한글", "x", "done", env)["headers"].values()))

    r = notify._build_telegram("T", "B", "done", {"FLEETDECK_TELEGRAM_TOKEN": "123:ABC",
                                                   "FLEETDECK_TELEGRAM_CHAT_ID": "-10042"})
    check("telegram: sendMessage URL with the bot token, chat_id and text",
          r["url"] == "https://api.telegram.org/bot123:ABC/sendMessage"
          and json.loads(r["body"]) == {"chat_id": "-10042", "text": "T\nB", "disable_web_page_preview": True})

    wenv = {"FLEETDECK_WEBHOOK_URL": "https://hooks.example.com/x", "FLEETDECK_WEBHOOK_TOKEN": "wh_secret"}
    r = notify._build_webhook("T", "B", ev, True, wenv)
    p = json.loads(r["body"])
    check("webhook: JSON with state/source/id/window/elapsed and bearer token",
          r["url"] == wenv["FLEETDECK_WEBHOOK_URL"] and r["headers"]["Authorization"] == "Bearer wh_secret"
          and p["state"] == "done" and p["source"] == "send_to_session" and p["id"] == SID
          and p["elapsed_s"] == 125 and p["answer_first_line"] == "All 42 tests passed.")
    p = json.loads(notify._build_webhook("T", "B", ev, False, {"FLEETDECK_WEBHOOK_URL": "u"})["body"])
    check("webhook: include_text=0 leaves out instruction/answer", "instruction" not in p and "answer_first_line" not in p)


# --- sending: stubs, error isolation, no secrets in logs ---------------------------------------------
def test_sending_stubs_error_isolation_no_secrets_in_logs():
    global sent  # read by a later test in this file
    sent, ran = [], []


    class Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False


    def fake_open(req, timeout):
        sent.append(req)
        if "telegram" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)
        if "hooks" in req.full_url:
            raise urllib.error.URLError(f"cannot reach {req.full_url}")
        return Resp()


    notify._http_open = fake_open
    real_run = notify.subprocess.run
    notify.subprocess.run = lambda argv, **kw: ran.append(argv) or type("R", (), {"returncode": 0})()
    set_env(NOTIFY="desktop,ntfy,telegram,webhook", NTFY_TOPIC="topic-secret", NTFY_TOKEN="tk_secret",
            TELEGRAM_TOKEN="999:BOTSECRET", TELEGRAM_CHAT_ID="chat-secret",
            WEBHOOK_URL="https://hooks.example.com/hook-secret", WEBHOOK_TOKEN="wh_secret")
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        res = notify._notify(ev)
    check("every backend is attempted; one failing doesn't stop the others",
          res == {"desktop": "ok", "ntfy": "http 200", "telegram": "http 401", "webhook": "error URLError"}
          and len(sent) == 3 and len(ran) == 1)
    check("requests are POSTs", all(r.get_method() == "POST" for r in sent))
    log = err.getvalue()
    check("logs contain no tokens, chat IDs, topics or URLs",
          log and not any(s in log for s in ("tk_secret", "BOTSECRET", "chat-secret", "topic-secret",
                                             "hook-secret", "wh_secret", "https://")))
    notify.subprocess.run = real_run


# --- watching a window -------------------------------------------------------------------------------
def test_watching_a_window():
    write(PEER)
    g = watch(deadline_in=0.3)
    check("no answer yet → timeout event after the deadline", next(g)["state"] == "timeout")

    write(PEER, ANSWER, TURN_END)
    ev2 = next(watch())
    check("answer + turn end → done with the reply", ev2["state"] == "done" and ev2["answer"].startswith("All 42 tests")
          and ev2["window"] == "my window" and ev2["source"] == "send_to_session")

    write(PEER, ANSWER, TYPED_NEXT)
    check("user typed a new instruction → interrupted", next(watch())["state"] == "interrupted")

    write(PEER, {**PEER, "origin": {**PEER["origin"], "body": "some other message"}})
    check("a different message is not mistaken for ours", next(watch(deadline_in=0.2))["state"] == "timeout")

    write(PEER)
    registry.clear()
    registry[SID] = {"window_status": "waiting"}
    g = watch()
    e1 = next(g)
    registry[SID] = {"window_status": "busy"}
    append(ANSWER, TURN_END)
    e2 = next(g)
    check("waiting for confirmation is reported, then the final answer", (e1["state"], e2["state"]) == ("waiting_for_user", "done"))

    write(PEER)
    registry[SID] = {"window_status": "busy"}
    g = watch()
    threading.Timer(0.1, lambda: registry.pop(SID, None)).start()
    check("window closes before answering → window_closed", next(g)["state"] == "window_closed")

    TYPED = {"type": "user", "timestamp": iso(TS0 + 1), "message": {"content": "build the docs"}}
    write(TYPED, ANSWER, TURN_END)
    ev3 = next(notify._watch_window(SID, "open_cli_window", "docs", "build the docs", None, TS0, "build the docs",
                                    time.time() + 5, poll=0.02))
    check("open_cli_window: anchored on the typed first instruction", ev3["state"] == "done" and ev3["source"] == "open_cli_window")

    MISSING = "55555555-5555-5555-5555-555555555555"
    g = notify._watch_window(MISSING, "open_cli_window", "new", "x", None, TS0, "x", time.time() + 0.2, poll=0.02)
    check("a window whose transcript doesn't exist yet is waited for (then times out)", next(g)["state"] == "timeout")


# --- a turn cut off by a refused permission prompt or Esc (no turn_duration record; 2.1.346, 12-14) ----------------
TOOL_USE = {"type": "assistant", "timestamp": iso(TS0 + 2),
            "message": {"content": [{"type": "text", "text": "Pushing now."},
                                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "git push origin main"}}]}}
REJECTED = {"type": "user", "timestamp": iso(TS0 + 3), "toolDenialKind": "user-rejected", "toolUseResult": "User rejected tool use",
            "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True,
                                     "content": "The user doesn't want to proceed with this tool use."}]}}
REFUSED_MARK = {"type": "user", "timestamp": iso(TS0 + 3),
                "message": {"content": [{"type": "text", "text": "[Request interrupted by user for tool use]"}]}}
ESC_MARK = {"type": "user", "timestamp": iso(TS0 + 3),
            "message": {"content": [{"type": "text", "text": "[Request interrupted by user]"}]}}


def test_refused_prompt_ends_the_watch():
    registry.clear()
    write(PEER, TOOL_USE, REJECTED, REFUSED_MARK)
    ev = next(watch(deadline_in=1.0))
    check("refused prompt → prompt_refused (not a timeout)", ev["state"] == "prompt_refused" and ev["answer"] == "Pushing now.")
    title, body = notify._format_event(ev, True)
    check("the notice says the prompt was refused", "prompt refused" in title and "refused in that window" in body)

    write(PEER, ANSWER, ESC_MARK)
    ev = next(watch(deadline_in=1.0))
    check("Esc → interrupted, marked as such", ev["state"] == "interrupted" and ev["ended_by"] == "interrupted"
          and "(Esc)" in notify._format_event(ev, True)[1])

    write(PEER, TOOL_USE, REJECTED)
    check("a rejected tool result alone (marker not written yet) doesn't end the turn",
          next(watch(deadline_in=0.2))["state"] == "timeout")

    write(PEER, {**ESC_MARK, "isSidechain": True})
    check("a sidechain marker is ignored", next(watch(deadline_in=0.2))["state"] == "timeout")


def test_refused_prompt_frees_close_and_is_reported():
    sent.clear()
    set_env(NOTIFY="webhook", WEBHOOK_URL="https://hooks3.local/x")
    registry.clear()
    registry[SID] = {"window_status": "idle"}
    write(PEER, TOOL_USE, REJECTED, REFUSED_MARK)
    key = f"msg:{SID}:1"
    status = notify._start_watch(key, "send_to_session", lambda dl: watch(deadline_in=5.0), True)
    check("the watch starts", status.startswith("watching"))
    for _ in range(300):
        if key not in state._watches:
            break
        time.sleep(0.01)
    check("the watch ends by itself after a refused prompt", key not in state._watches)
    check("close_cli_window no longer refuses with 'still watching'",
          policy._close_refusal({"sid": SID}, {"status": "idle"}, False, {SID: {}}) is None)
    payload = json.loads(sent[-1].data)
    check("the webhook carries state prompt_refused", payload["state"] == "prompt_refused")

    r = claude._wait_reply(SID, BODY, TS0, 2)
    check("get_reply: done, with turn_ended and a note not to retry",
          r["reply_status"] == "done" and r["turn_ended"] == "prompt_refused" and "Don't retry" in r["reply_note"])
    scan = claude._deck_scan(F)
    check("deck_status scan: turn done, turn_ended shown", scan["turn_done"] is True and scan["turn_ended"] == "prompt_refused")

    write(PEER, ANSWER, TURN_END)
    check("a normal turn has no turn_ended", "turn_ended" not in claude._deck_scan(F)
          and "turn_ended" not in claude._wait_reply(SID, BODY, TS0, 1))


# --- close_cli_window right after a reply ends (12-15: refused once as "completion watch running") ---------------
def _wait_until(cond, timeout=3.0):
    end = time.time() + timeout
    while not cond() and time.time() < end:
        time.sleep(0.01)
    return cond()


def test_close_is_not_refused_once_the_watched_reply_is_done():
    """The watch polls every 5 s and then sends its notice, so it stays registered for a while after the answer ends.
    close_cli_window must go by the reply itself, not by the watch still being registered."""
    set_env(NOTIFY="webhook", WEBHOOK_URL="https://hooks4.local/x")
    registry.clear()
    registry[SID] = {"window_status": "busy"}
    write(PEER)
    key = f"msg:{SID}:2"
    # The watch registers its reply check before its first poll. Waiting only for that registration was flaky: if the
    # watch thread's first poll ran after the answer below was appended, it saw the reply done and ended at once.
    # So wait for the watch thread to have read the transcript (its first poll) before appending the answer.
    real_scan, looked = claude._reply_scan, threading.Event()

    def scan(*a, **kw):
        out = real_scan(*a, **kw)
        if threading.current_thread().name == f"notify-{key}":
            looked.set()
        return out
    claude._reply_scan = scan
    status = notify._start_watch(key, "send_to_session", lambda dl: notify._watch_window(
        SID, "send_to_session", "my window", "please run the tests", BODY, TS0, None, dl, poll=5.0), True)
    try:
        check("the watch starts", status.startswith("watching"))
        check("the watch has taken its first look", looked.wait(3) and SID in state._watch_checks)
        check("working (busy) → refused", policy._close_refusal({"sid": SID}, {"status": "busy"}, False, {SID: {}}))
        check("registry idle but the reply isn't finished → still refused as watched",
              "watching" in (policy._close_refusal({"sid": SID}, {"status": "idle"}, False, {SID: {}}) or ""))
        append(ANSWER, TURN_END)
        registry[SID] = {"window_status": "idle"}
        check("the watch is still registered (it sleeps between polls)", key in state._watches)
        check("reply done → close not refused, without waiting for the watch's next poll",
              policy._close_refusal({"sid": SID}, {"status": "idle"}, False, {SID: {}}) is None)
    finally:
        claude._reply_scan = real_scan
        with state._watch_lock:
            state._watches.pop(key, None)


def test_a_watch_that_has_not_looked_yet_still_counts():
    sid = "66666666-6666-6666-6666-666666666666"
    with state._watch_lock:
        state._watches[f"open:{sid}"] = {"source": "open_cli_window", "started": time.time()}
    try:
        check("no check registered yet → still refused (conservative)",
              "watching" in (policy._close_refusal({"sid": sid}, {"status": "idle"}, False, {sid: {}}) or ""))
    finally:
        with state._watch_lock:
            state._watches.pop(f"open:{sid}", None)


# --- watching a run_task task --------------------------------------------------------------------------
def test_watching_a_run_task_task():
    def make_task(tid, status_seq):
        d = TMP / "state/tasks" / tid
        d.mkdir()
        (d / "meta.json").write_text(json.dumps({"pid": 1, "cwd": "/w/myrepo", "prompt": "summarize", "started_at": "x",
                                                 "started_ts": time.time() - 61}))
        seq = iter(status_seq)
        return lambda task_id: next(seq)


    real_status = claude._status
    claude._status = make_task("t1", [{"status": "running"}, {"status": "done", "result": "Summary: fine"}])
    ev4 = next(notify._watch_task("t1", time.time() + 5, poll=0.01))
    check("run_task: done with result, window = folder, elapsed from task start",
          ev4["state"] == "done" and ev4["answer"] == "Summary: fine" and ev4["window"] == "run_task in myrepo"
          and ev4["elapsed_s"] >= 60)
    for st, want in (("failed", "failed"), ("cancelled", "cancelled"), ("unknown", "failed")):
        claude._status = make_task(f"t-{st}", [{"status": st, "error": "boom"}])
        check(f"run_task: status {st} → {want}", next(notify._watch_task(f"t-{st}", time.time() + 5, poll=0.01))["state"] == want)
    claude._status = make_task("t2", [{"status": "running"}] * 1000)
    check("run_task: still running at the deadline → timeout",
          next(notify._watch_task("t2", time.time() + 0.1, poll=0.01))["state"] == "timeout")
    claude._status = real_status


# --- starting watches: notify=false, limit, thread cleanup -------------------------------------------
def test_starting_watches_notify_false_limit_thread_cleanup():
    sent.clear()
    set_env(NOTIFY="webhook", WEBHOOK_URL="https://hooks2.local/x", NOTIFY_MAX_WATCHES="2")
    check("notify=false → no watch", notify._start_watch("a", "run_task", lambda dl: iter(()), False) == "off (notify=false)"
          and not state._watches)
    blocker = {"go": False}


    def slow(dl):
        while not blocker["go"]:
            time.sleep(0.01)
        yield {"state": "done", "source": "run_task", "id": "x", "window": "w", "instruction": "i", "answer": "a", "elapsed_s": 1}


    s1 = notify._start_watch("w1", "run_task", slow, True)
    s2 = notify._start_watch("w2", "run_task", slow, True)
    s3 = notify._start_watch("w3", "run_task", slow, True)
    check("watches start and say how they will notify", s1.startswith("watching") and "webhook" in s1 and s2.startswith("watching"))
    check("over the limit → not watching, with the env var named", s3.startswith("not watching") and "MAX_WATCHES" in s3)
    check("the same key isn't watched twice", notify._start_watch("w1", "run_task", slow, True) == "already watching")
    blocker["go"] = True
    for _ in range(200):
        if not state._watches:
            break
        time.sleep(0.01)
    check("finished watches send and free their slot", not state._watches and len(sent) == 2)


# --- tools: result keys unchanged when the feature is off ---------------------------------------------
def test_tools_result_keys_unchanged_when_the_feature_is_off():
    claude._start = lambda *a, **k: "stub-task"
    claude._wait = lambda task_id, wait_seconds: {"task_id": task_id, "status": "running"}
    set_env()
    check("run_task result has no notify key when notifications are off", "notify" not in tools.run_task("hi"))
    set_env(NOTIFY="desktop")
    check("run_task(notify=false) says so", tools.run_task("hi", notify=False).get("notify") == "off (notify=false)")


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
