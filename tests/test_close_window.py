"""close_cli_window: refusal rules, pid-reuse safety, normal shutdown, timeout and force. Real child processes stand in
for windows; no Claude Code window is touched.

    uv run pytest tests/test_close_window.py
"""
import asyncio
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from unittest import mock

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-close-")).resolve()
for d in ("projects/p", "reg", "state/tasks", "home/Projects"):
    (TMP / d).mkdir(parents=True)
for k in [k for k in os.environ if k.startswith(("FLEETDECK_", "CLAUDE_" "CLI_MCP_"))]:
    del os.environ[k]
os.environ["FLEETDECK_APPROVAL_DESKTOP"] = "off"  # never a real approval dialog during tests
os.environ.update(HOME=str(TMP / "home"), FLEETDECK_PROJECTS_DIR=str(TMP / "projects"), FLEETDECK_REGISTRY_DIR=str(TMP / "reg"),
                  FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_NO_FALLBACK="1", FLEETDECK_CONFIRM="client-approval")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck import approvals, policy, state, terminals, tools  # noqa: E402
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


def close(sid, force=False, label=None, dialog=None):
    """force=True is approved on a (fake) desktop dialog unless dialog=False: force needs an out-of-band answer;
    client-approval alone is refused (docs/oob-approval.md D1, D10)."""
    o = next(o for o in opts() if o["sid"] == sid)
    use_dialog = force if dialog is None else dialog
    with contextlib.ExitStack() as st:
        if use_dialog:
            from fakes.fake_desktop import FakeDesktop
            svc = approvals.ApprovalService(tools._grant_root(), None, desktop=FakeDesktop(auto="a", delay=0.05),
                                            handlers={"grant": tools._approve_grant, "close_window": tools._approve_close},
                                            dialog_poll=0.02)
            st.callback(svc.stop)
            st.enter_context(mock.patch.object(tools, "_approval_service", lambda: (svc, {"configured": False})))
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


def test_force_refused_with_client_approval_only():
    sid, p = window(status="busy")
    r = close(sid, force=True, dialog=False)
    assert r["closed"] is False and r["outcome"] == "force_refused" and "auto mode" in r["reason"] and p.poll() is None
    assert "/exit" in r["next_step"]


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


# --- force through out-of-band approval (docs/oob-approval.md D1, D4) ---------------------------------------------
from fakes.fake_telegram import CHAT, FakeAPI  # noqa: E402

BOT = {"token": "123456789:AAH" + "x" * 32, "chat_id": CHAT, "user_id": CHAT, "source": "test"}


@pytest.fixture
def phone(monkeypatch):
    import shutil
    shutil.rmtree(approvals.approvals_dir(tools._grant_root()), ignore_errors=True)
    api = FakeAPI(approvals.ChannelError)
    svc = approvals.ApprovalService(tools._grant_root(), BOT, api=api, poll_timeout=0, sleep=lambda s: time.sleep(0.01),
                                    handlers={"grant": tools._approve_grant, "close_window": tools._approve_close})
    api.svc = svc
    monkeypatch.setattr(tools, "_approval_service", lambda: (svc, {"configured": True, "source": "test", "problem": None}))
    monkeypatch.setattr(state, "APPROVAL_WAIT", 3)
    yield svc, api
    svc.stop()


def test_force_with_phone_approval_closes(phone):
    svc, api = phone
    api.auto = "a"
    sid, p = window(status="busy")
    r = close(sid, force=True, dialog=False)  # no desktop dialog: the phone is the confirmation
    assert r["closed"] is True and "out of band" in r["confirmed"] and r["approval"]["status"] == "used", r
    assert p.poll() is not None and "force" in api.sent[-1]["text"] and "working" in api.sent[-1]["text"]


def test_force_asks_phone_and_desktop_and_the_phone_wins(phone):
    from fakes.fake_desktop import FakeDesktop
    svc, api = phone
    svc.desktop, svc.dialog_poll = FakeDesktop(), 0.02
    api.auto = "d"
    sid, p = window(status="busy")
    r = close(sid, force=True, dialog=False)
    assert r["closed"] is False and r["outcome"] == "denied_by_owner" and p.poll() is None
    assert r["approval"]["asked_on"] == {"phone": "sent", "desktop": "shown"}
    assert svc.desktop.procs[-1].terminated  # the dialog was closed when the phone answered


def test_force_pending_then_approved_later(phone, monkeypatch):
    svc, api = phone
    monkeypatch.setattr(state, "APPROVAL_WAIT", 0)
    sid, p = window(status="busy")
    r = close(sid, force=True, dialog=False)
    assert r["closed"] is False and r["outcome"] == "pending_owner" and p.poll() is None
    assert tools._approval_view(sid)["approval"]["status"] == "pending"
    assert svc.handle_update(api.press("a")) == "approved"
    assert p.poll() is not None or p.wait(5) is not None
    assert tools._approval_view(sid)["approval"]["status"] == "used"


def test_force_not_closed_when_the_window_changed_meanwhile(phone, monkeypatch):
    svc, api = phone
    monkeypatch.setattr(state, "APPROVAL_WAIT", 0)
    sid, p = window(status="busy")
    close(sid, force=True, dialog=False)
    ENTRIES[sid]["status"], ENTRIES[sid]["waitingFor"] = "waiting", "permission prompt"
    assert svc.handle_update(api.press("a")) == "failed"
    assert p.poll() is None and "permission prompt" in tools._approval_view(sid)["approval"]["detail"]


def test_force_channel_failure_is_refused(phone):
    svc, api = phone
    api.fail_send = "http 401"
    sid, p = window(status="busy")
    r = close(sid, force=True, dialog=False)
    assert r["closed"] is False and r["outcome"] == "approval_channel_error" and p.poll() is None
    assert "Don't retry with force" in r["next_step"]


def test_normal_close_doesnt_ask_the_phone(phone):
    svc, api = phone
    sid, p = window()
    assert close(sid)["closed"] is True and api.sent == []
