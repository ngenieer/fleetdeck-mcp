"""Approval audit record (fleetdeck/audit.py, ROADMAP §9): the file format and its whitelist, rotation, and what the
approval service, grant_action's client-side paths and self_check write and show. Fake channels only — no dialog,
no network.

    uv run pytest tests/test_audit.py
"""
import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-audit-")).resolve()
os.environ.update(FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_PROJECTS_DIR=str(TMP / "p"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "r"), FLEETDECK_NO_FALLBACK="1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fakes.fake_desktop import FakeDesktop  # noqa: E402
from fakes.fake_telegram import FakeAPI  # noqa: E402

from fleetdeck import approvals, audit, tools  # noqa: E402

ENV = dict(os.environ)
SID = "11111111-1111-4111-8111-111111111111"
TOKEN = "123456789:AAH" + "y" * 32  # fake
CFG = {"token": TOKEN, "chat_id": 7001, "user_id": 7001, "source": "test"}
WHO = {"sender": "planner", "client": "claude-ai"}


def window(**kw):
    return {"session_id": SID, "pid": 1, "proc_start": "1", "name": "win-a", "cwd": "/w/app", "requester": WHO, **kw}


def make(svc, kind="grant", params=None):
    return svc.create(kind, window(), params or {"action": "git_push", "remote": "origin", "branch": "main",
                                                 "remote_url_sha256": "ab" * 32, "repo": "/w/app"},
                      "Action: git push (one time, no force)", ["Window: win-a", "Remote: origin → https://x.invalid/r"])


def ok(rec):
    return {"ok": True, "status": approvals.APPROVED, "grant_id": "g" * 32, "note": "done"}


@pytest.fixture
def desk(tmp_path):
    d = FakeDesktop()
    svc = approvals.ApprovalService(tmp_path, handlers={"grant": ok, "close_window": ok}, desktop=d, dialog_poll=0.01)
    yield svc, d, tmp_path
    svc.stop()


def wait_for(fn, t=3.0):
    end = time.time() + t
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.01)
    return False


# --- the file ----------------------------------------------------------------------------------------------------------
def test_append_keeps_only_whitelisted_fields(tmp_path):
    assert audit.append(tmp_path, {"event": "requested", "request_id": "r1", "token": TOKEN, "lines": ["secret"],
                                   "window": {"session_id": SID, "window_name": "w", "cwd": "/x", "pid": 9},
                                   "target": {"remote": "origin", "remote_url": "https://u:p@x.invalid"},
                                   "sender": {"sender": "a\nb", "client": "c", "chat_id": 5}})
    e = audit.recent(tmp_path)[-1]
    assert set(e) == {"at", "ts", "event", "request_id", "window", "target", "sender"}
    assert e["window"] == {"session_id": SID, "window_name": "w", "cwd": "/x"}
    assert e["target"] == {"remote": "origin"} and e["sender"] == {"sender": "a b", "client": "c"}
    text = audit.path(tmp_path).read_text()
    assert TOKEN not in text and "secret" not in text and "x.invalid" not in text
    assert stat.S_IMODE(audit.path(tmp_path).stat().st_mode) == 0o600
    assert stat.S_IMODE(audit.audit_dir(tmp_path).stat().st_mode) == 0o700


def test_unknown_events_are_not_written(tmp_path):
    assert audit.append(tmp_path, {"event": "whatever"}) is False and audit.recent(tmp_path) == []


def test_rotation_keeps_two_files_and_recent_reads_across_them(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "MAX_BYTES", 400)
    for i in range(30):
        audit.append(tmp_path, {"event": "decided", "request_id": f"r{i:02d}", "outcome": "denied"})
    d = audit.audit_dir(tmp_path)
    assert sorted(p.name for p in d.iterdir() if not p.name.startswith(".")) == ["approvals.jsonl", "approvals.jsonl.1"]
    assert sum(p.stat().st_size for p in d.glob("approvals.jsonl*")) < 3 * 400
    assert [e["request_id"] for e in audit.recent(tmp_path, 3)] == ["r27", "r28", "r29"]


def test_a_write_failure_does_not_raise(tmp_path):
    (tmp_path / "audit").write_text("not a folder")
    assert audit.append(tmp_path, {"event": "requested"}) is False


# --- the approval service --------------------------------------------------------------------------------------------
def test_request_and_desktop_approval_are_recorded(desk):
    svc, d, root = desk
    r = make(svc)
    d.press("a")
    assert wait_for(lambda: len(audit.recent(root, 10)) == 2)
    req, dec = audit.recent(root, 10)
    assert req["event"] == "requested" and req["request_id"] == r["request_id"] and req["channels"] == ["desktop"]
    assert req["window"] == {"session_id": SID, "window_name": "win-a", "cwd": "/w/app"} and req["sender"] == WHO
    assert req["action"] == "git_push" and req["target"] == {"remote": "origin", "branch": "main"}
    assert dec["event"] == "decided" and dec["outcome"] == "approved" and dec["channel"] == "desktop"
    assert dec["grant_id"] == "g" * 32
    text = audit.path(root).read_text()
    assert r["match_code"] not in text and "x.invalid" not in text and "Window:" not in text


def test_deny_and_timeout_are_recorded(desk):
    svc, d, root = desk
    make(svc)
    d.press("d")
    assert wait_for(lambda: len(audit.recent(root, 10)) == 2)
    assert audit.recent(root)[-1]["outcome"] == "denied" and audit.recent(root)[-1]["channel"] == "desktop"
    r = make(svc, kind="close_window", params={"force": True})
    svc.clock = lambda: time.time() + 1000
    svc.expire_due()
    last = audit.recent(root)[-1]
    assert last["request_id"] == r["request_id"] and last["action"] == "close_window_force"
    assert last["outcome"] == "timeout" and "channel" not in last


def test_phone_approval_is_recorded_as_phone(tmp_path):
    api = FakeAPI(approvals.ChannelError)
    svc = approvals.ApprovalService(tmp_path, CFG, api=api, handlers={"grant": ok}, poll_timeout=0,
                                    sleep=lambda s: time.sleep(0.01))
    try:
        make(svc)
        assert svc.handle_update(api.press("a")) == "approved"
    finally:
        svc.stop()
    req, dec = audit.recent(tmp_path, 10)
    assert req["channels"] == ["phone"] and dec["channel"] == "phone" and dec["outcome"] == "approved"
    assert TOKEN not in audit.path(tmp_path).read_text() and "7001" not in audit.path(tmp_path).read_text()


def test_no_channel_reached_is_recorded(tmp_path):
    svc = approvals.ApprovalService(tmp_path, handlers={}, desktop=FakeDesktop(available=False))
    try:
        make(svc)
    finally:
        svc.stop()
    req, dec = audit.recent(tmp_path, 10)
    assert req["event"] == "requested" and "channels" not in req
    assert dec["outcome"] == "expired" and dec["reason"] == "channel_error"


def test_failed_action_after_approval_is_recorded(tmp_path):
    d = FakeDesktop()
    svc = approvals.ApprovalService(tmp_path, desktop=d, dialog_poll=0.01,
                                    handlers={"grant": lambda rec: {"ok": False, "reason": "the window closed"}})
    try:
        make(svc)
        d.press("a")
        assert wait_for(lambda: len(audit.recent(tmp_path, 10)) == 2)
    finally:
        svc.stop()
    dec = audit.recent(tmp_path)[-1]
    assert dec["outcome"] == "approved_not_done" and dec["channel"] == "desktop" and dec["reason"] == "the window closed"


def test_orphans_after_a_restart_are_recorded(tmp_path):
    rec, _ = approvals.new_request("grant", window(), {"action": "git_merge", "source": "f", "into": "main"}, [], "t")
    rec["owner_pid"] = 0
    approvals._write(tmp_path, rec)
    for done in approvals.expire_orphans(tmp_path):
        approvals.audit_decided(tmp_path, done)
    e = audit.recent(tmp_path)[-1]
    assert e["outcome"] == "expired" and e["reason"] == "restart" and e["target"] == {"source": "f", "into": "main"}


# --- the server side ---------------------------------------------------------------------------------------------------
def test_client_side_grant_is_recorded_with_its_channel(monkeypatch):
    root = tools._grant_root()
    opt = {"sid": SID, "window_cwd": "/w/app"}
    tools._audit_client(opt, {"pid": 1, "procStart": "1"}, "win-a", WHO, "git_push", {"remote": "origin", "branch": "x"},
                        "client-approval", "approved", "h" * 32)
    req, dec = audit.recent(root, 2)
    assert req["request_id"] == dec["request_id"] and req["channels"] == ["client-approval"]
    assert dec["channel"] == "client-approval" and dec["outcome"] == "approved" and dec["grant_id"] == "h" * 32
    assert dec["window"]["cwd"] == "/w/app" and dec["sender"] == WHO


def test_requester_label_is_cleaned():
    class Ctx:
        session = None
    who = tools._requester(Ctx(), SID, "a" * 80 + "\nnext")
    assert who["client"] is None and len(who["sender"]) <= 40 and "\n" not in who["sender"]


def test_self_check_shows_a_short_summary(monkeypatch):
    root = tools._grant_root()
    for i in range(7):
        audit.append(root, {"event": "decided", "request_id": f"{i:032x}", "action": "git_push", "outcome": "denied",
                            "channel": "phone", "window": {"session_id": SID, "window_name": "win-a", "cwd": "/w"},
                            "sender": WHO})
    rep = tools._audit_report()
    assert len(rep["recent"]) == tools.AUDIT_RECENT and rep["file"].endswith("audit/approvals.jsonl")
    row = rep["recent"][-1]
    assert row["outcome"] == "denied" and row["channel"] == "phone" and row["window_name"] == "win-a"
    assert row["request_id"] == f"{6:032x}"[:8] and row["sender"] == WHO and "cwd" not in json.dumps(row)
    assert tools._approval_report()["audit"]["recent"] == rep["recent"]
