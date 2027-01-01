"""The completion relay, fleetdeck's side (fleetdeck/relay.py): what is signalled when, order and retries, restarts,
reading one instruction's answer with get_reply(watch_id), and that a relay that is off or broken changes nothing.

No real relay, key file or window: a fake relay on 127.0.0.1, fake transcripts and registry, temporary folders, and a
clock the tests move. One test runs the real relay code of relay/ in Node (skipped without Node 22.13+).

    uv run pytest tests/test_relay_client.py
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-relay-")).resolve()
for d in ("projects/p", "reg", "state/tasks", "home/Projects", "cfg"):
    (TMP / d).mkdir(parents=True)
KEY = "signal-key-for-tests-0123456789abcdef"
KEY_FILE = TMP / "cfg/relay-secrets.env"
KEY_FILE.write_text(f"CONNECTOR_KEY=connector-key-for-tests-0123456789\nSIGNAL_KEY={KEY}\n")
KEY_FILE.chmod(0o600)
(TMP / "cfg").chmod(0o700)
os.environ.update(HOME=str(TMP / "home"), FLEETDECK_CWD=str(TMP / "home/Projects"), FLEETDECK_ALLOWED_ROOTS=str(TMP),
                  FLEETDECK_PROJECTS_DIR=str(TMP / "projects"), FLEETDECK_REGISTRY_DIR=str(TMP / "reg"),
                  FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_NO_FALLBACK="1", FLEETDECK_CONFIRM="client-approval")
for k in ("FLEETDECK_NOTIFY", "FLEETDECK_CLAUDE_BIN", "FLEETDECK_RELAY_TIMEOUT"):
    os.environ.pop(k, None)
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent / "fakes")]
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fake_relay import FakeRelay  # noqa: E402

from fleetdeck import relay, state, terminals, tools  # noqa: E402
from fleetdeck.agents import base, claude, delivery  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run
SECRET_WORDS = ("zebra", "giraffe", "my-window", "/home/", str(TMP), KEY, "connector-key")


class Clock:
    """Stands in for the time module inside relay.py."""
    strftime, localtime = staticmethod(time.strftime), staticmethod(time.localtime)

    def __init__(self):
        self.now = time.time()

    def time(self):
        return self.now

    monotonic = time


WINDOWS: dict[str, dict] = {}


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(relay, "time", c)
    return c


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    WINDOWS.clear()
    monkeypatch.setattr(claude, "_open_sessions_registry", lambda: {k: dict(v) for k, v in WINDOWS.items()})
    monkeypatch.setattr(claude.time, "sleep", lambda s, _real=time.sleep: _real(min(s, 0.05)))
    forget()
    yield
    for _ in range(300):  # a thread a test started ends once nothing is left to watch
        with relay._lock:
            relay._own.clear()
            relay._others_open = False
            if relay._thread is None:
                break
        relay._wake.set()
        time.sleep(0.01)
    shutil.rmtree(TMP / "state/relay", ignore_errors=True)


def forget():
    """As if this server process had just started."""
    relay._own.clear()
    relay._health.update(failures=0, next_try=0.0, last=None, last_ok_at=None, clock_offset_s=None)
    relay._next_heartbeat = relay._next_adopt = relay._next_look = 0.0
    relay._others_open = False


@pytest.fixture
def fake(monkeypatch, clock):
    """The relay is on, and the test drives the background work itself with step()."""
    r = FakeRelay(KEY, clock.time)
    monkeypatch.setenv("FLEETDECK_RELAY_URL", r.url)
    monkeypatch.setenv("FLEETDECK_RELAY_KEY_FILE", str(KEY_FILE))
    monkeypatch.setattr(relay, "_ensure_thread", lambda: None)
    relay._next_heartbeat = clock.now + relay.HEARTBEAT_S
    yield r
    r.close()


@pytest.fixture
def step(clock):
    def go(seconds=5.0):
        clock.now += seconds
        return relay._round(clock.now)
    return go


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int(t % 1 * 1000):03d}Z"


def full(msg):
    return claude.ClaudeAdapter().envelope(msg, "me", "claude-ai")


def peer(msg, t):
    return {"type": "user", "isMeta": True, "uuid": str(uuid.uuid4()), "timestamp": iso(t), "cwd": str(TMP),
            "message": {"content": "wrapped"}, "origin": {"kind": "peer", "name": "fleetdeck", "body": full(msg)}}


def says(text, t):
    return {"type": "assistant", "uuid": str(uuid.uuid4()), "timestamp": iso(t),
            "message": {"content": [{"type": "text", "text": text}]}}


def turn_end(t):
    return {"type": "system", "subtype": "turn_duration", "uuid": str(uuid.uuid4()), "timestamp": iso(t)}


def append(sid, *recs):
    with open(TMP / f"projects/p/{sid}.jsonl", "a") as f:
        f.write("".join(json.dumps(r) + "\n" for r in recs))


def window(status="busy"):
    sid = str(uuid.uuid4())
    WINDOWS[sid] = {"window_status": status, "window_name": "my-window", "pid": 1, "window_cwd": str(TMP)}
    append(sid, {"type": "system", "timestamp": iso(time.time() - 3600), "cwd": str(TMP)})
    return sid


def send(sid, msg, at):
    append(sid, peer(msg, at + 0.2))
    return relay.start("window", sid, since=at, body=full(msg))


# ── off, or misconfigured ───────────────────────────────────────────────────────────────────────────────────────────
def test_off_by_default_nothing_is_written_or_sent(monkeypatch):
    monkeypatch.setattr(relay, "_http_open", lambda *a, **k: pytest.fail("sent"))
    assert relay.start("task", "t", since=time.time()) is None
    assert relay.result(None, finished=False) == {}
    relay.resume()
    assert relay._thread is None and not (TMP / "state/relay").exists()
    assert relay.report() == {"on": False, "problem": None, "timeout": 21600, "why_off": "FLEETDECK_RELAY_URL isn't set"}
    assert "completion relay is on" not in tools.mcp.instructions


@pytest.mark.parametrize("url,ok", [
    ("https://relay.example.dev", True), ("https://relay.example.dev/", True), ("https://relay.example.dev/mcp", True),
    ("http://127.0.0.1:1234", True), ("http://relay.example.dev", False), ("relay.example.dev", False),
    ("https://relay.example.dev/v1/signal", False), ("https://relay.example.dev/mcp?key=secretvalue", False),
    ("https://user:secretvalue@relay.example.dev", False), ("https://[secretvalue", False),
])
def test_url_is_checked_and_never_quoted(monkeypatch, url, ok):
    monkeypatch.setenv("FLEETDECK_RELAY_URL", url)
    monkeypatch.setenv("FLEETDECK_RELAY_KEY_FILE", str(KEY_FILE))
    cfg, report = relay.config()
    assert (cfg is not None) is ok is report["on"]
    assert "example" not in json.dumps(report) and "secretvalue" not in json.dumps(report)
    if ok and "example" in url:
        assert cfg["url"] == "https://relay.example.dev"


def test_key_file_must_be_private_and_hold_the_key(monkeypatch, tmp_path):
    monkeypatch.setenv("FLEETDECK_RELAY_URL", "https://relay.example.dev")
    f = tmp_path / "k.env"
    monkeypatch.setenv("FLEETDECK_RELAY_KEY_FILE", str(f))
    assert "not found" in relay.config()[1]["problem"]
    f.write_text(f"SIGNAL_KEY={KEY}\n")
    f.chmod(0o644)
    assert "needs 600" in relay.config()[1]["problem"]
    f.chmod(0o600)
    assert relay.config()[0]["key"] == KEY
    for text in ("", "SIGNAL_KEY=short\n", f"CONNECTOR_KEY={KEY}\n"):
        f.write_text(text)
        cfg, report = relay.config()
        assert cfg is None and "SIGNAL_KEY" in report["problem"] and KEY not in json.dumps(report)
        assert relay.start("task", "t", since=time.time()) is None


def test_an_unreachable_key_file_turns_the_relay_off_and_never_raises(monkeypatch, tmp_path):
    monkeypatch.setenv("FLEETDECK_RELAY_URL", "https://relay.example.dev")
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "k.env").write_text(f"SIGNAL_KEY={KEY}\n")
    locked.chmod(0)
    try:
        for path in (str(locked / "k.env"), "~no-such-user-here/k.env"):
            monkeypatch.setenv("FLEETDECK_RELAY_KEY_FILE", path)
            cfg, report = relay.config()
            assert cfg is None and report["on"] is False and "key file" in report["problem"]
            assert path not in json.dumps(report)
            r = subprocess.run([sys.executable, "-c", "from fleetdeck import tools"], env=dict(os.environ),
                               cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
            assert r.returncode == 0, r.stderr[-500:]  # the server still starts
    finally:
        locked.chmod(0o700)


def test_timeout_is_separate_from_notifications(monkeypatch, fake, clock):
    monkeypatch.setenv("FLEETDECK_NOTIFY_TIMEOUT", "3600")
    monkeypatch.setenv("FLEETDECK_NOTIFY_MAX_WATCHES", "1")
    sid = window()
    a, b = send(sid, "one", clock.now), send(sid, "two", clock.now)
    assert a.ends_at - clock.now == b.ends_at - clock.now == 21600 and not state._watches
    monkeypatch.setenv("FLEETDECK_RELAY_TIMEOUT", "99999999")
    assert relay.config()[0]["timeout"] == 6 * 86400


# ── what is signalled ───────────────────────────────────────────────────────────────────────────────────────────────
def test_register_heartbeat_done_and_nothing_private_leaves(fake, clock, step):
    sid = window()
    w = send(sid, "feed the zebra", clock.now)
    step(0)
    assert fake.signals() == ["working"] and w.acked == 1
    for _ in range(61):
        step()
    assert [p for p, _ in fake.requests].count("/v1/heartbeat") == 1
    append(sid, says("the giraffe is fed", clock.now), turn_end(clock.now))
    assert step() is False  # nothing left
    assert fake.signals() == ["working", "done"] and not relay._own
    sent = "\n".join(fake.raw)
    for word in (*SECRET_WORDS, sid, os.uname().nodename):
        assert word not in sent, word
    allowed = {"/v1/signal": {"watch_id", "seq", "state", "lease_s", "max_s"}, "/v1/heartbeat": {"watch_ids", "lease_s"}}
    assert all(set(d) == allowed[p] for p, d in fake.requests)
    path = TMP / f"state/relay/watches/{w.watch_id}.json"
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700


def test_a_prompt_wakes_the_chat_only_after_30_seconds(fake, clock, step):
    sid = window()
    w = send(sid, "go", clock.now)
    step(0)
    WINDOWS[sid]["window_status"] = "waiting"
    for _ in range(6):
        step()
    assert fake.signals() == ["working"]
    step()
    assert fake.signals() == ["working", "needs_user"]
    for _ in range(20):
        step()
    assert fake.signals() == ["working", "needs_user"]  # once per stop
    WINDOWS[sid]["window_status"] = "busy"
    step()
    assert fake.signals()[-1] == "working"
    WINDOWS[sid]["window_status"] = "waiting"
    step(), step(10)
    WINDOWS[sid]["window_status"] = "busy"  # answered within 30 s: nobody is told
    step()
    assert fake.signals() == ["working", "needs_user", "working"] and w.seq == 3


def test_a_second_stop_right_after_the_first_is_told_too(fake, clock, step):
    sid = window("waiting")
    send(sid, "go", clock.now)
    step(0), step(31)
    assert fake.signals() == ["working", "needs_user"]
    append(sid, says("approved, next step", clock.now))  # answered and stopped again between two looks
    step(), step(31)
    assert fake.signals() == ["working", "needs_user", "needs_user"]


def test_a_stop_the_result_already_told_doesnt_wake_the_chat(fake, clock, step):
    sid = window("waiting")
    w = send(sid, "go", clock.now)
    out = tools._relay_part(w, {"reply_status": "waiting_for_user"})
    assert "First tell the user" in out["relay"]["next_step"]
    step(0), step(31), step(31)
    assert fake.signals() == ["working"]


@pytest.mark.parametrize("record,want", [
    ({"type": "user", "message": {"content": "[Request interrupted by user for tool use]"}}, "prompt_refused"),
    ({"type": "user", "message": {"content": "[Request interrupted by user]"}}, "interrupted"),
    ({"type": "user", "message": {"content": "do something else"}}, "interrupted"),
])
def test_other_ends(fake, clock, step, record, want):
    sid = window()
    send(sid, "go", clock.now)
    step(0)
    append(sid, {**record, "timestamp": iso(clock.now + 1)})
    step()
    assert fake.signals()[-1] == want


def test_window_closed_after_two_looks(fake, clock, step):
    sid = window()
    send(sid, "go", clock.now)
    step(0)
    WINDOWS.pop(sid)
    step()
    assert fake.signals() == ["working"]
    step()
    assert fake.signals() == ["working", "window_closed"]


@pytest.mark.parametrize("end", ["window_closed", "timeout"])
def test_the_transcript_is_read_again_before_an_end_without_an_answer(fake, clock, step, end):
    """A huge transcript is re-read less often; an answer that ended in between must not be reported as a closed window."""
    sid = window()
    w = send(sid, "go", clock.now)
    step(0)
    relay._own[w.watch_id][1].next_scan = clock.now + 10 ** 9
    append(sid, says("fed", clock.now), turn_end(clock.now))
    if end == "window_closed":
        WINDOWS.pop(sid)
        step(), step()
    else:
        step(6 * 3600)
    assert fake.signals() == ["working", "done"]


def test_a_prompt_of_earlier_work_that_holds_up_the_instruction_is_told(fake, clock, step):
    sid = window("waiting")
    w = relay.start("window", sid, since=clock.now, body=full("queued behind the prompt"))
    step(0), step(31)
    assert fake.signals() == ["working", "needs_user"] and w.record is None


def test_timeout_and_tasks(fake, clock, step, monkeypatch):
    monkeypatch.setenv("FLEETDECK_RELAY_TIMEOUT", "60")
    status = {"t1": "running", "t2": "running"}
    monkeypatch.setattr(claude, "_status", lambda tid: {"task_id": tid, "status": status[tid]})
    a, b = (relay.start("task", t, since=clock.now) for t in ("t1", "t2"))
    step(0)
    status["t2"] = "failed"
    step()
    assert fake.signals(b.watch_id) == ["working", "failed"]
    step(56)
    assert fake.signals(a.watch_id) == ["working", "timeout"]


def test_startup_question(fake, clock, step, monkeypatch):
    sid = str(uuid.uuid4())
    monkeypatch.setattr(claude, "_startup_prompt_view", lambda *a: {"state": "waiting_for_startup_prompt", "note": "n"})
    relay.start("window", sid, since=clock.now, typed="first")
    step(0), step(40)
    assert fake.signals() == ["working"]
    step(10), step()
    assert fake.signals() == ["working", "needs_user_startup"]
    WINDOWS[sid] = {"window_status": "busy"}
    step()
    assert fake.signals()[-1] == "working"


# ── a relay that is down, slow or has forgotten ─────────────────────────────────────────────────────────────────────
def test_retries_with_pauses_and_sends_only_the_newest_state(fake, clock, step):
    sid = window()
    w = send(sid, "go", clock.now)
    fake.mode = "down"
    step(0)
    n = len(fake.raw)
    step(1)
    assert len(fake.raw) == n == 1  # not before 2 s
    assert relay.result(w, finished=False)["relay"]["status"] == "unavailable"
    for _ in range(40):
        step()
    assert 4 < len(fake.raw) < 12
    append(sid, says("ok", clock.now), turn_end(clock.now))
    step()
    fake.mode = None
    step(61)
    assert fake.signals() == ["done"] and not relay._own
    assert relay._health["failures"] == 0


def test_lost_answer_is_resent_with_the_same_number(fake, clock, step, monkeypatch):
    sid = window()
    w = send(sid, "go", clock.now)
    real, calls = relay._http_open, []

    def flaky(req, timeout):
        r = real(req, timeout=timeout)
        calls.append(1)
        if len(calls) == 1:
            r.close()
            raise TimeoutError
        return r
    monkeypatch.setattr(relay, "_http_open", flaky)
    step(0), step()
    assert [d["seq"] for _, d in fake.requests] == [1, 1] and w.acked == w.seq == 1


def test_wrong_clock_and_wrong_key_are_reported_not_hammered(fake, clock, step):
    sid = window()
    send(sid, "go", clock.now)
    fake.clock = lambda: clock.now + 1000
    step(0)
    for _ in range(20):
        step()
    assert len(fake.raw) == 1
    r = relay.report()
    assert r["last_send"]["outcome"] == "http 401" and abs(r["clock_offset_s"] - 1000) <= 2 and r["failures_in_a_row"] == 1
    assert fake.url not in json.dumps(r) and KEY not in json.dumps(r)
    fake.clock = clock.time
    step(300)
    assert fake.signals() == ["working"] and "clock_offset_s" not in relay.report()


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirects_are_refused(fake, clock, step, status):
    other = FakeRelay(KEY, clock.time)
    try:
        w = send(window(), "go", clock.now)
        fake.redirect = (status, other.url)
        step(0)
        assert other.raw == [] and w.acked == 0
        assert relay.report()["last_send"]["outcome"] == f"http {status}"
        fake.redirect = None
        step(301)
        assert fake.signals() == ["working"] and w.acked == 1
    finally:
        other.close()


@pytest.mark.parametrize("answer", [{}, {"ok": True}, {"seq": "2"}, {"seq": True}, {"seq": None}])
def test_an_answer_without_a_number_is_a_failure(fake, clock, step, answer):
    sid = window()
    w = send(sid, "go", clock.now)
    step(0)
    append(sid, turn_end(clock.now + 1))
    fake.mode = answer
    step()
    assert w.state == "done" and w.acked == 1 and w.watch_id in relay._own and relay._health["failures"] == 1
    fake.mode = None
    step(10)
    assert fake.signals() == ["working", "done"]


def test_a_refused_message_doesnt_block_the_others(fake, clock, step):
    sid = window()
    a = send(sid, "one", clock.now)
    fake.mode = 400
    step(0)
    fake.mode = None
    b = send(sid, "two", clock.now)
    step()
    assert a.acked == 1 and b.acked == 1 and fake.signals(b.watch_id) == ["working"]


def test_a_relay_that_forgot_the_watch_gets_it_again(fake, clock, step):
    sid = window()
    w = send(sid, "go", clock.now)
    step(0)
    fake.watches.clear()
    step(300), step()
    assert fake.watches[w.watch_id] == {"seq": 2, "state": "working"}
    last = fake.requests[-1][1]
    assert last["max_s"] == int(w.ends_at - clock.now)  # the limit isn't prolonged


def test_a_newer_number_at_the_relay_is_overtaken(fake, clock, step):
    w = send(window(), "go", clock.now)
    fake.watches[w.watch_id] = {"seq": 7, "state": "needs_user"}
    step(0), step()
    assert fake.watches[w.watch_id] == {"seq": 8, "state": "working"}


# ── restarts ────────────────────────────────────────────────────────────────────────────────────────────────────────
def dead_owner(w):
    p = TMP / f"state/relay/watches/{w.watch_id}.json"
    d = json.loads(p.read_text())
    d["owner"] = {"pid": os.getpid(), "start": "1"}  # the pid now belongs to another process
    p.write_text(json.dumps(d))


def test_a_new_server_goes_on_with_the_watches(fake, clock, step):
    sid = window()
    going, ended, asking = send(sid, "one", clock.now), None, None
    ended = send(other := window(), "two", clock.now)
    asking = send(third := window("waiting"), "three", clock.now)
    step(0), step(31)
    assert fake.signals(asking.watch_id) == ["working", "needs_user"]
    for w in (going, ended, asking):
        dead_owner(w)
    forget()
    append(other, says("finished meanwhile", clock.now), turn_end(clock.now))  # while no server ran
    step(1000)
    assert fake.signals(going.watch_id) == ["working", "working"]
    assert fake.signals(ended.watch_id)[-1] == "done"
    step(40)
    assert fake.signals(asking.watch_id) == ["working", "needs_user", "needs_user"]  # said again, not a new stop
    assert set(relay._own) == {going.watch_id, asking.watch_id}
    seqs = [d["seq"] for p, d in fake.requests if d.get("watch_id") == going.watch_id]
    assert seqs == [1, 2] and WINDOWS[third]


def test_resume_at_server_start_runs_by_itself(monkeypatch):
    fake = FakeRelay(KEY)
    monkeypatch.setenv("FLEETDECK_RELAY_URL", fake.url)
    monkeypatch.setenv("FLEETDECK_RELAY_KEY_FILE", str(KEY_FILE))
    try:
        sid, now = window(), time.time()
        append(sid, peer("go", now), turn_end(now + 1))
        w = relay.Watch("w_" + "1" * 32, "window", sid, now, now + 600, body=full("go"), seen_open=True, acked=1,
                        owner={"pid": os.getpid(), "start": "1"})
        relay._save(w)
        relay.resume()
        for _ in range(200):
            if fake.signals()[-1:] == ["done"]:
                break
            time.sleep(0.02)
        assert fake.signals()[-1:] == ["done"]
    finally:
        fake.close()


def test_a_live_servers_watches_are_left_alone(fake, clock, step):
    w = send(window(), "go", clock.now)
    step(0)
    p = TMP / f"state/relay/watches/{w.watch_id}.json"
    d = json.loads(p.read_text())
    parent = os.getppid()
    d["owner"] = {"pid": parent, "start": relay._proc_start(parent)}
    p.write_text(json.dumps(d))
    forget()
    assert step() is True and not relay._own  # keeps looking in case that server ends
    assert json.loads(p.read_text())["owner"]["pid"] == parent


def test_old_files_are_deleted(fake, clock, step):
    sid = window()
    w = send(sid, "go", clock.now)
    append(sid, turn_end(clock.now + 1))
    step(0), step()
    p = TMP / f"state/relay/watches/{w.watch_id}.json"
    step(6 * 86400)
    assert p.exists()
    step(2 * 86400)
    assert not p.exists()


# ── reading one instruction's answer ────────────────────────────────────────────────────────────────────────────────
OPENING = "Please run the following check and report the result in one line. " * 4


def test_two_instructions_that_start_alike_keep_their_own_answers(fake, clock, step):
    sid = window()
    t = clock.now = float(int(clock.now))
    a = send(sid, OPENING + "A", t)
    b = send(sid, OPENING + "B", t + 0.5)  # within the same second
    append(sid, says("nothing yet", t + 1))
    step(0)
    assert a.record and b.record and a.record != b.record
    # rebuilt the way a window handles them one after the other
    (TMP / f"projects/p/{sid}.jsonl").unlink()
    c = str(uuid.uuid4())
    WINDOWS[c] = {"window_status": "busy"}
    x = send(c, OPENING + "A", t)
    append(c, says("answer A", t + 1), turn_end(t + 2))
    y = send(c, OPENING + "B", t + 3)
    step()
    assert fake.signals(x.watch_id) == ["working", "done"] and fake.signals(y.watch_id) == ["working"]
    r = tools.get_reply(watch_id=x.watch_id, wait_seconds=0)
    assert (r["reply_status"], r["reply"], r["watch_id"], r["cli_session_id"]) == ("done", "answer A", x.watch_id, c)
    assert r["newer_turns"]["count"] == 1
    assert tools.get_reply(watch_id=y.watch_id, wait_seconds=0)["reply_status"] == "still_working"
    assert tools.get_reply(c, 0)["reply_status"] == "still_working"  # as before: the last message


def test_identical_instructions_and_one_turn_for_both(fake, clock, step):
    sid = window()
    a = send(sid, "again", clock.now)
    step(0)
    b = send(sid, "again", clock.now)
    append(sid, says("both done", clock.now + 1), turn_end(clock.now + 2))
    step()
    assert fake.signals(a.watch_id)[-1] == fake.signals(b.watch_id)[-1] == "done" and a.record != b.record
    assert "same turn" in tools.get_reply(watch_id=a.watch_id, wait_seconds=0)["reply_note"]


@pytest.mark.parametrize("second", ["A", "B"])
def test_a_queued_instruction_never_takes_a_finished_ones_answer(fake, clock, step, second):
    """Both are sent while the window is busy, so the first reaches the transcript after the second was sent."""
    sid, t = window(), clock.now
    a = relay.start("window", sid, since=t, body=full(OPENING + "A"))
    b = relay.start("window", sid, since=t + 1, body=full(OPENING + second))
    append(sid, peer(OPENING + "A", t + 60), says("answer A", t + 61), turn_end(t + 62))
    step(65)
    assert fake.signals(a.watch_id) == ["working", "done"] and a.watch_id not in relay._own
    step(), step()
    assert fake.signals(b.watch_id) == ["working"] and b.record is None
    assert tools.get_reply(watch_id=b.watch_id, wait_seconds=0)["reply_status"] == "still_working"
    forget()  # a new server process only has the files
    dead_owner(b)
    step(0), step()
    assert relay.find(b.watch_id).record is None
    append(sid, peer(OPENING + second, t + 90), says("answer 2", t + 91), turn_end(t + 92))
    step(20)
    assert tools.get_reply(watch_id=b.watch_id, wait_seconds=0)["reply"] == "answer 2"


def test_an_instruction_that_scrolled_far_back_is_still_found(fake, clock, step, monkeypatch):
    monkeypatch.setattr(claude, "_SCAN_TAIL", 2000)
    sid = window()
    w = send(sid, "long work", clock.now)
    append(sid, *[says("x" * 300, clock.now + 1) for _ in range(100)])
    step(0)
    assert w.record
    append(sid, says("finally", clock.now + 2), turn_end(clock.now + 3))
    step()
    assert fake.signals() == ["working", "done"]
    assert tools.get_reply(watch_id=w.watch_id, wait_seconds=0)["reply"].endswith("finally")


def test_get_reply_arguments(fake, clock, step):
    with pytest.raises(ValueError, match="cli_session_id or watch_id"):
        tools.get_reply()
    for bad in ("w_x", "../../etc/passwd", "w_" + "0" * 32):
        with pytest.raises(ValueError, match="watch_id"):
            tools.get_reply(watch_id=bad)
    task = relay.start("task", "0101-000000-abcdef", since=clock.now)
    with pytest.raises(ValueError, match="get_task"):
        tools.get_reply(watch_id=task.watch_id)
    w = relay.start("window", window(), since=clock.now, body=full("queued"))
    assert tools.get_reply(watch_id=w.watch_id, wait_seconds=0)["reply_status"] == "still_working"


# ── through the tools ───────────────────────────────────────────────────────────────────────────────────────────────
def deliver_stub(monkeypatch, sid, reply=None):
    def deliver(target, message, timeout):
        now = time.time()
        append(sid, {**peer("x", now), "origin": {"kind": "peer", "name": "fleetdeck", "body": message.body}})
        if reply:
            append(sid, says(reply, now), turn_end(now))
        return base.Delivery(delivered=True, stage="delivered", via="socket",
                             extra={"delivered": True, "stage": "delivered", "target_session_id": sid})
    monkeypatch.setattr(delivery, "deliver", deliver)
    monkeypatch.setattr(tools, "_window_options", lambda: [{"sid": sid, "label": "win", "stable_label": "win",
                                                            "window_name": "my-window", "window_cwd": str(TMP)}])


def send_tool(sid, **kw):
    return asyncio.run(tools.send_to_session("feed the zebra", None, target=sid, target_label="win", **kw))


def test_send_to_session(monkeypatch, fake):
    sid = window()
    deliver_stub(monkeypatch, sid)
    r = send_tool(sid, wait_reply_seconds=0)["relay"]
    assert r["status"] == "registering" and r["after"] == 0 and relay.WATCH_ID.fullmatch(r["watch_id"])
    assert r["read_with"] == f'get_reply(watch_id="{r["watch_id"]}")' and "wait_for_completion" in r["next_step"]
    relay._round(time.time())
    assert relay._own[r["watch_id"]][0].acked == 1
    assert "relay" not in send_tool(sid, wait_reply_seconds=0, notify=False)
    done = window()
    deliver_stub(monkeypatch, done, reply="fed")
    r = send_tool(done, wait_reply_seconds=5)
    assert r["reply_status"] == "done" and "relay" not in r


def test_a_message_that_arrived_altered_isnt_watched(monkeypatch, fake):
    """The helper session may change a message. Its answer couldn't be told from another's, so the result says so."""
    sid = window()
    deliver_stub(monkeypatch, sid)
    real = delivery.deliver

    def altered(*a, **k):
        d = real(*a, **k)
        d.extra["exact_match"] = False
        return d
    monkeypatch.setattr(delivery, "deliver", altered)
    r = send_tool(sid, wait_reply_seconds=0)
    assert r["sent"] and r["relay"]["status"] == "not_watched" and not relay._own


def test_run_task(monkeypatch, fake):
    st = {"status": "running"}
    monkeypatch.setattr(claude, "_start", lambda *a, **k: "0101-000000-abcdef")
    monkeypatch.setattr(claude, "_wait", lambda tid, s: {"task_id": tid, **st})
    r = tools.run_task("hi")["relay"]
    assert r["read_with"] == 'get_task(task_id="0101-000000-abcdef")'
    st["status"] = "done"
    assert "relay" not in tools.run_task("hi")


def test_open_cli_window(monkeypatch, fake):
    sid = str(uuid.uuid4())

    def launch(self, req, port):
        WINDOWS[sid] = {"window_status": "busy"}
        t = {"as_tab": False, "layout": None, "tmux_target": None, "was_running": False, "launch": "x", "terminal": "xterm"}
        return base.Launch(session_id=sid, argv=[], terminal_adapter="xterm", opened_as="window", extra={
            "terminal": t, "remote_control": False, "sender": {}, "window_mcp": "none", "mcp_servers": []})
    monkeypatch.setattr(claude.ClaudeAdapter, "launch", launch)
    monkeypatch.setattr(terminals, "port", lambda *a: None)
    monkeypatch.setattr(tools, "_window_options", lambda: [{"sid": sid, "label": "win"}])
    r = tools.open_cli_window("first", cwd=str(TMP), name="n", wait_seconds=1, wait_reply_seconds=0)
    w = relay.find(r["relay"]["watch_id"])
    assert w.typed == "first" and w.target == sid
    now = time.time()
    append(sid, {"type": "user", "uuid": "u1", "timestamp": iso(now), "message": {"content": "first" + claude._first_prompt_envelope("me", "c")}},
           says("hello", now), turn_end(now))
    relay._next_look = 0
    relay._round(now + 1)
    assert fake.signals()[-1] == "done"
    assert tools.get_reply(watch_id=w.watch_id, wait_seconds=0)["reply"] == "hello"


@pytest.mark.parametrize("mode", ["hang", "down", "gone"])
def test_a_broken_relay_neither_fails_nor_slows_the_tools(monkeypatch, mode):
    fake = FakeRelay(KEY)
    monkeypatch.setenv("FLEETDECK_RELAY_URL", fake.url)
    monkeypatch.setenv("FLEETDECK_RELAY_KEY_FILE", str(KEY_FILE))
    fake.mode = mode
    if mode == "gone":
        fake.close()
    sid = window()
    deliver_stub(monkeypatch, sid)
    try:
        t0 = time.monotonic()
        first = send_tool(sid, wait_reply_seconds=0)
        for _ in range(100):  # the real background thread is now in the request, or has failed
            if fake.raw or relay._health["failures"]:
                break
            time.sleep(0.02)
        t1 = time.monotonic()
        for _ in range(5):
            r = send_tool(sid, wait_reply_seconds=0)
            tools.get_reply(sid, 0)
            tools.get_reply(watch_id=r["relay"]["watch_id"], wait_seconds=0)
            relay.report()
        assert time.monotonic() - t1 < 1.5 and t1 - t0 < 3
        assert first["sent"] and r["sent"] and r["delivered"]
        if mode != "hang":
            for _ in range(100):
                if relay._health["failures"]:
                    break
                time.sleep(0.02)
            r = send_tool(sid, wait_reply_seconds=0)["relay"]
            assert r["status"] == "unavailable" and "don't wait on it" in r["next_step"]
    finally:
        fake.released.set()
        if mode != "gone":
            fake.close()


def test_an_unwritable_state_folder_doesnt_fail_the_send(monkeypatch, fake):
    sid = window()
    deliver_stub(monkeypatch, sid)
    (TMP / "state/relay").write_text("in the way")
    try:
        r = send_tool(sid, wait_reply_seconds=0)
        assert r["sent"] and r["relay"]["status"] == "registering"
        relay._round(time.time())
        assert fake.signals() == ["working"]
    finally:
        (TMP / "state/relay").unlink()


def test_background_thread_registers_finishes_and_ends(monkeypatch):
    fake = FakeRelay(KEY)
    monkeypatch.setenv("FLEETDECK_RELAY_URL", fake.url)
    monkeypatch.setenv("FLEETDECK_RELAY_KEY_FILE", str(KEY_FILE))
    monkeypatch.setattr(relay, "POLL_S", 0.6)
    sid = window()
    send(sid, "go", time.time())

    def until(cond):
        for _ in range(300):
            if cond():
                return True
            time.sleep(0.02)
    try:
        assert until(lambda: fake.signals() == ["working"])
        append(sid, turn_end(time.time()))
        assert until(lambda: fake.signals() == ["working", "done"])
        assert until(lambda: relay._thread is None)
    finally:
        fake.close()


def test_self_check_shows_state_but_no_secrets(fake, clock, step, capsys):
    send(window(), "go", clock.now)
    step(0)
    r = tools.self_check()["config"]["relay"]
    assert r["on"] and r["last_send"]["outcome"] == "ok" and r["last_send"]["what"] == "working" and r["watches"] == 1
    shown = json.dumps(r) + capsys.readouterr().err
    assert fake.url not in shown and KEY not in shown and not relay.WATCH_ID.search(shown)


def test_server_instructions_mention_the_relay_only_when_it_is_on():
    code = "from fleetdeck import tools; print(tools.mcp.instructions)"
    root = Path(__file__).resolve().parents[1]

    def run(**env):
        return subprocess.run([sys.executable, "-c", code], cwd=root, env={**os.environ, **env}, capture_output=True,
                              text=True, check=True).stdout
    off = run()
    on = run(FLEETDECK_RELAY_URL="https://relay.example.dev", FLEETDECK_RELAY_KEY_FILE=str(KEY_FILE))
    assert "completion relay" not in off and on.startswith(off.rstrip("\n")) and "schedule" in on


# ── against the real relay code ─────────────────────────────────────────────────────────────────────────────────────
def _node_ok():
    node = shutil.which("node")
    if not node or not (Path(__file__).resolve().parents[1] / "relay/src/app.js").exists():  # relay/ isn't in the sdist
        return False
    v = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip().lstrip("v").split(".")
    return (int(v[0]), int(v[1])) >= (22, 13)


@pytest.mark.skipif(not _node_ok(), reason="needs Node 22.13+")
def test_with_the_real_relay_code(monkeypatch):
    connector = "connector-key-for-tests-0123456789"
    script = Path(__file__).resolve().parent / "fakes/relay_node.mjs"
    p = subprocess.Popen(["node", "--no-warnings", str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         env={"PATH": os.environ["PATH"], "CONNECTOR_KEY": connector, "SIGNAL_KEY": KEY})
    try:
        url = f"http://127.0.0.1:{int(p.stdout.readline())}"
        monkeypatch.setenv("FLEETDECK_RELAY_URL", url)
        monkeypatch.setenv("FLEETDECK_RELAY_KEY_FILE", str(KEY_FILE))
        monkeypatch.setattr(relay, "_ensure_thread", lambda: None)

        def mcp(method, **params):
            name = params.get("taskId") or params.get("name")
            params["_meta"] = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                               "io.modelcontextprotocol/clientCapabilities": {"extensions": {"io.modelcontextprotocol/tasks": {}}}}
            req = urllib.request.Request(url + "/mcp", method="POST", headers={
                "Authorization": f"Bearer {connector}", "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method, "Mcp-Name": name},
                data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode())
            with relay._http_open(req, timeout=10) as r:
                return json.loads(r.read())["result"]
        sid = window()
        w = send(sid, "go", time.time())
        relay._round(time.time())
        assert w.acked == 1
        task = mcp("tools/call", name="wait_for_completion", arguments={"watch_id": w.watch_id, "after": 0})
        assert task["resultType"] == "task" and mcp("tasks/get", taskId=task["taskId"])["status"] == "working"
        relay._next_heartbeat = 0
        relay._round(time.time())
        assert relay._health["last"]["what"] == "heartbeat" and relay._health["last"]["outcome"] == "ok" and w.seq == 1
        append(sid, turn_end(time.time()))
        relay._next_look = 0
        relay._round(time.time())
        done = mcp("tasks/get", taskId=task["taskId"])
        assert done["status"] == "completed" and "state: done" in done["result"]["content"][0]["text"]
    finally:
        p.stdin.close()
        p.wait(10)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
