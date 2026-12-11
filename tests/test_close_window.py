"""close_cli_window: refusal rules, pid-reuse safety, normal shutdown, timeout and force. Real child processes stand in
for windows; no Claude Code window is touched.

    uv run pytest tests/test_close_window.py
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-close-")).resolve()
for d in ("projects/p", "reg", "state/tasks", "home/Projects"):
    (TMP / d).mkdir(parents=True)
for k in [k for k in os.environ if k.startswith(("FLEETDECK_", "CLAUDE_" "CLI_MCP_"))]:
    del os.environ[k]
os.environ.update(HOME=str(TMP / "home"), FLEETDECK_PROJECTS_DIR=str(TMP / "projects"), FLEETDECK_REGISTRY_DIR=str(TMP / "reg"),
                  FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_NO_FALLBACK="1", FLEETDECK_CONFIRM="client-approval")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck import policy, state, terminals, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)
PROCS: list[subprocess.Popen] = []
ENTRIES: dict[str, dict] = {}
OPENED: dict[str, dict] = {}

EXITS_ON_TERM = "import time\nwhile True: time.sleep(0.1)"
IGNORES_TERM = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nwhile True: time.sleep(0.1)"


class Ctx:  # no in-chat form support → falls through to client-approval
    session = None


def spawn(code):
    p = subprocess.Popen([sys.executable, "-c", code])
    PROCS.append(p)
    time.sleep(0.2)
    return p


def window(code=EXITS_ON_TERM, status="idle", waiting_for=None, opened=True, rc=False):
    p = spawn(code)
    sid = str(uuid.uuid4())
    ENTRIES[sid] = {"pid": p.pid, "procStart": claude._proc_start(p.pid), "sessionId": sid, "status": status,
                    "waitingFor": waiting_for, "name": f"win-{sid[:4]}", "cwd": "/w/app",
                    **({"bridgeSessionId": "session_x"} if rc else {})}
    (TMP / "reg" / f"{p.pid}.json").write_text(json.dumps(ENTRIES[sid]))
    with open(TMP / f"projects/p/{sid}.jsonl", "w") as f:
        f.write(json.dumps({"type": "user", "message": {"content": "hi"}, "timestamp": "2026-12-11T10:00:00.000Z"}) + "\n")
    if opened:
        OPENED[sid] = {"prompt": "hi", "at": "2026-12-11T10:00:00", "terminal": "ptyxis"}
    return sid, p


def opts():
    return [{"sid": s, "window_name": e["name"], "label": f"{e['name']} — Ptyxis terminal · /w/app",
             "stable_label": f"{e['name']} — Ptyxis terminal · /w/app", "window_cwd": "/w/app",
             "window_status": e["status"]} for s, e in ENTRIES.items() if claude._pid_alive(e["pid"], e["procStart"])]


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    ENTRIES.clear()
    OPENED.clear()
    monkeypatch.setattr(claude, "_registry_entry", lambda sid: ENTRIES.get(sid))
    monkeypatch.setattr(claude, "_window_options", opts)
    monkeypatch.setattr(state, "_opened_load", lambda: dict(OPENED))
    monkeypatch.setattr(policy, "_form_elicitation_supported", lambda ctx: False)
    monkeypatch.setattr(state, "CONFIRM_MODE", "client-approval")
    monkeypatch.setattr(claude, "CLOSE_TIMEOUT", 1.0)
    yield
    for p in PROCS:
        if p.poll() is None:
            p.kill()
        p.wait()
    PROCS.clear()


def close(sid, force=False, label=None):
    o = next(o for o in opts() if o["sid"] == sid)
    return asyncio.run(tools.close_cli_window(Ctx(), target=sid, target_label=label or o["label"], force=force))


def test_normal_close():
    sid, p = window(rc=True)
    r = close(sid)
    assert r["closed"] is True and r["method"] == "SIGTERM" and r["exit_ms"] < 1000, r
    assert p.poll() is not None
    assert r["transcript_kept"] is True and r["registry"] == "stale entry removed"  # the fake process doesn't remove it
    assert r["resume"] == f"cd /w/app && claude --resume {sid}"
    assert "offline" in r["remote_control_note"] and r["terminal"] == "ptyxis"


def test_requires_target_and_matching_label():
    sid, p = window()
    with pytest.raises(ValueError, match="required"):
        asyncio.run(tools.close_cli_window(Ctx(), target=sid))
    with pytest.raises(ValueError, match="doesn't match"):
        close(sid, label="some other window")
    with pytest.raises(ValueError, match="Not an open window"):
        asyncio.run(tools.close_cli_window(Ctx(), target=str(uuid.uuid4()), target_label="x"))
    assert p.poll() is None


@pytest.mark.parametrize("status,waiting_for,force,why", [
    ("busy", None, False, "working"),
    ("waiting", "input", False, "waiting for the user"),
    ("waiting", "permission prompt", False, "permission prompt"),
    ("waiting", "permission prompt", True, "even with force"),
])
def test_refused_states(status, waiting_for, force, why):
    sid, p = window(status=status, waiting_for=waiting_for)
    r = close(sid, force=force)
    assert r["closed"] is False and why in r["reason"], r
    assert p.poll() is None  # nothing was signalled


def test_force_overrides_busy_and_waiting():
    sid, p = window(status="busy")
    assert close(sid, force=True)["closed"] is True and p.poll() is not None


def test_not_opened_by_fleetdeck(monkeypatch):
    sid, p = window(opened=False)
    r = close(sid)
    assert r["closed"] is False and "wasn't opened by fleetdeck" in r["reason"] and p.poll() is None
    monkeypatch.setenv("FLEETDECK_CLOSE_SCOPE", "all")
    assert close(sid)["closed"] is True


def test_pending_watch_refused(monkeypatch):
    sid, p = window()
    monkeypatch.setitem(state._watches, f"open:{sid}", {"source": "open_cli_window", "started": time.time()})
    r = close(sid)
    assert r["closed"] is False and "watching" in r["reason"] and p.poll() is None
    assert close(sid, force=True)["closed"] is True


def test_timeout_without_force_leaves_it():
    sid, p = window(code=IGNORES_TERM)
    r = close(sid)
    assert r["closed"] is False and "force=true" in r["next_step"] and p.poll() is None


def test_timeout_with_force_kills():
    sid, p = window(code=IGNORES_TERM)
    r = close(sid, force=True)
    assert r["closed"] is True and r["method"] == "SIGTERM → SIGKILL (force)" and p.poll() is not None


def test_pid_reuse_never_signalled(monkeypatch):
    sid, p = window()
    ENTRIES[sid]["procStart"] = "12345"  # the registered process is gone and the pid now belongs to another process
    with pytest.raises(ValueError, match="already ended"):
        claude._close_window({"sid": sid, "window_name": "w", "window_cwd": "/w"}, force=True)
    assert p.poll() is None


def test_declined_desktop_dialog(monkeypatch):
    sid, p = window()
    monkeypatch.setattr(state, "CONFIRM_MODE", "auto")
    monkeypatch.setattr(policy, "_native_dialog_available", lambda: True)
    monkeypatch.setattr(policy, "_native_confirm", lambda *a: "cancel")
    r = close(sid)
    assert r["closed"] is False and r["outcome"] == "declined_by_user" and p.poll() is None


def test_tmux_cleanup(monkeypatch):
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        out = "1\n" if argv[1] == "list-panes" else ""
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(terminals.shutil, "which", lambda b: "/usr/bin/tmux")
    monkeypatch.setattr(terminals.subprocess, "run", fake_run)
    assert terminals._tmux_cleanup("work:@7") == "closed (removed the dead pane)"
    assert calls[-1] == ["tmux", "kill-window", "-t", "@7"]
    monkeypatch.setattr(terminals.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "no window"))
    assert terminals._tmux_cleanup("work:@7") == "closed"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
