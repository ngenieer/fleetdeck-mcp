"""A newly opened window registers before it writes its transcript. Waiting for its answer (open_cli_window,
get_reply) and addressing it (send_to_session's target) must not fail in that gap (bug seen 12-11: open_cli_window
ended with "No transcript for session ..." although the window had opened and answered).

    uv run pytest tests/test_fresh_window.py
"""
import json
import os
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-fresh-")).resolve()
for d in ("projects/p", "reg", "state", "home/Projects"):
    (TMP / d).mkdir(parents=True)
os.environ.update(HOME=str(TMP / "home"), FLEETDECK_CWD=str(TMP / "home/Projects"),
                  FLEETDECK_ALLOWED_ROOTS=str(TMP), FLEETDECK_PROJECTS_DIR=str(TMP / "projects"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "reg"), FLEETDECK_STATE=str(TMP / "state"),
                  FLEETDECK_NO_FALLBACK="1")
for k in ("FLEETDECK_TERMINAL", "FLEETDECK_TERMINAL_CMD", "FLEETDECK_REMOTE_CONTROL", "FLEETDECK_NOTIFY"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck import notify, policy, terminals, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)
OPEN: set[str] = set()  # session IDs the fake registry reports as open


@pytest.fixture(autouse=True)
def stubs(monkeypatch):
    OPEN.clear()
    monkeypatch.setattr(claude, "_open_sessions_registry", lambda: {s: {"pid": 1} for s in OPEN})
    monkeypatch.setattr(claude, "_window_options", lambda: [{"sid": s, "label": f"win {s[:8]}", "host": "Test"} for s in OPEN])
    monkeypatch.setattr(claude, "_window_state", lambda sid: ("idle", None))
    monkeypatch.setattr(notify, "_start_watch", lambda *a: None)
    monkeypatch.setattr(terminals, "_pick_terminal", lambda env: "ptyxis")
    monkeypatch.setattr(policy, "_native_env", lambda: {"WAYLAND_DISPLAY": "wayland-0"})
    monkeypatch.setattr(terminals, "_session_env", lambda: None)  # no real systemd / D-Bus / Ptyxis probes
    monkeypatch.setattr(terminals, "_tab_host_running", lambda adapter: False)
    monkeypatch.setattr(terminals, "_activate_service", lambda name, env: False)
    monkeypatch.setattr(claude.time, "sleep", lambda s, _real=time.sleep: _real(min(s, 0.1)))


def iso(t=None):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t or time.time())) + ".000Z"


def write_transcript(sid, prompt, answer="PONG"):
    recs = [{"type": "user", "message": {"role": "user", "content": prompt}, "timestamp": iso(), "cwd": str(TMP)},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": answer}]}, "timestamp": iso()},
            {"type": "system", "subtype": "turn_duration", "timestamp": iso()}]
    with open(TMP / f"projects/p/{sid}.jsonl", "w") as f:
        f.write("".join(json.dumps(r) + "\n" for r in recs))


def test_wait_reply_waits_for_the_transcript():
    sid = str(uuid.uuid4())
    OPEN.add(sid)
    threading.Timer(0.6, write_transcript, (sid, "hello")).start()
    r = claude._wait_reply(sid, None, 0.0, 5, typed="hello")
    assert r["reply_status"] == "done" and r["reply"] == "PONG", r


def test_wait_reply_no_transcript_in_time_is_not_an_error():
    sid = str(uuid.uuid4())
    OPEN.add(sid)
    assert claude._wait_reply(sid, None, 0.0, 1, typed="hello") == {"reply_status": "message_not_found"}


def test_unknown_session_still_refused():
    with pytest.raises(ValueError, match="No transcript"):
        claude._wait_reply(str(uuid.uuid4()), None, 0.0, 1)
    with pytest.raises(ValueError, match="No transcript"):
        claude._session_id(str(uuid.uuid4()))


def test_session_id_accepts_open_window_without_transcript():
    sid = str(uuid.uuid4())
    OPEN.add(sid)
    assert claude._session_id(sid) == sid
    assert claude._session_id(sid[:8].upper()) == sid


def _open(monkeypatch, write_after=None, prompt="Reply with PONG"):
    launched = []
    real_popen = tools.subprocess.Popen

    def fake_popen(argv, **kw):
        if "--session-id" not in argv:  # e.g. the pgrep that subprocess.run starts
            return real_popen(argv, **kw)
        sid = argv[argv.index("--session-id") + 1]
        launched.append(sid)
        OPEN.add(sid)  # registers at once …
        if write_after is not None:  # … but writes its transcript later
            threading.Timer(write_after, write_transcript, (sid, prompt)).start()

    monkeypatch.setattr(tools.subprocess, "Popen", fake_popen)
    return tools.open_cli_window(prompt, cwd=str(TMP), name="fresh", wait_seconds=3, wait_reply_seconds=3, notify=False)


def test_open_cli_window_transcript_appears_late(monkeypatch):
    r = _open(monkeypatch, write_after=0.8)
    assert r["opened"] is True and r["target_label"] and r["reply_status"] == "done" and r["reply"] == "PONG", r


def test_open_cli_window_transcript_never_appears(monkeypatch):
    r = _open(monkeypatch, write_after=None)
    assert r["opened"] is True and r["session_id"] and r["target_label"], r
    assert r["reply_status"] == "still_working" and "reply_note" in r, r


def test_get_reply_on_fresh_window(monkeypatch):
    r = _open(monkeypatch, write_after=None)
    g = tools.get_reply(r["session_id"], wait_seconds=1)
    assert g["reply_status"] == "still_working" and g["answering"].startswith("first instruction"), g
    write_transcript(r["session_id"], "Reply with PONG")
    g = tools.get_reply(r["session_id"][:8], wait_seconds=1)
    assert g["reply_status"] == "done" and g["reply"] == "PONG", g


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
