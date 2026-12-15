"""The approval channel contract (docs/oob-approval.md §7b): every channel — Telegram, the desktop dialog, and a
third channel that exists only in the tests — passes the same tests, and a channel added through the registry works
without any change to ApprovalService. Fakes only: no bot, no dialog on the screen.

    uv run pytest tests/test_approval_channels.py
"""
import inspect
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-channels-")).resolve()
os.environ.update(FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_PROJECTS_DIR=str(TMP / "p"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "r"), FLEETDECK_NO_FALLBACK="1",
                  FLEETDECK_APPROVAL_CONFIG=str(TMP / "cfg/approval-telegram.json"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fakes.fake_channel import PagerChannel  # noqa: E402
from fakes.fake_desktop import FakeDesktop  # noqa: E402
from fakes.fake_telegram import FakeAPI  # noqa: E402

from fleetdeck import approval_channels, approvals  # noqa: E402
from fleetdeck.approval_channels.base import ApprovalChannel  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run

CHAT = 7001
TOKEN = "123456789:AAH" + "x" * 32  # fake
CFG = {"token": TOKEN, "chat_id": CHAT, "user_id": CHAT, "source": "test"}
SID = "11111111-1111-4111-8111-111111111111"


# --- one driver per channel: build it with fakes, answer as the owner, see that it was tidied up -------------------
class Telegram:
    cls = approval_channels.TelegramChannel

    def make(self):
        self.api = FakeAPI(approvals.ChannelError)
        return self.cls(CFG, api=self.api, poll_timeout=0, sleep=lambda s: time.sleep(0.01))

    def answer(self, ch, rid, action):
        ch.handle_update(self.api.press("a" if action == "approve" else "d"))

    def tidied(self, ch, rec):
        return any(mid == rec["message_id"] for mid, _ in self.api.edits)


class Desktop:
    cls = approval_channels.DesktopChannel

    def make(self):
        self.dialog = FakeDesktop()
        return self.cls(dialog=self.dialog, dialog_poll=0.01)

    def answer(self, ch, rid, action):
        self.dialog.press("a" if action == "approve" else "d")

    def tidied(self, ch, rec):
        return self.dialog.procs[-1].poll() is not None  # answered there, or closed by the service


class Pager:
    cls = PagerChannel

    def make(self):
        return self.cls()

    def answer(self, ch, rid, action):
        ch.press(rid, action)

    def tidied(self, ch, rec):
        return rec["request_id"] in ch.finished


DRIVERS = [Telegram, Desktop, Pager]
assert {d.cls for d in DRIVERS} >= set(approval_channels.REGISTRY), "every registered channel has a contract driver"


@pytest.fixture(params=DRIVERS, ids=lambda d: d.cls.__name__)
def chan(request, tmp_path):
    drv = request.param()
    ch = drv.make()
    calls = []

    def handler(rec):
        calls.append(rec["request_id"])
        return {"ok": True, "status": approvals.APPROVED, "note": "done"}

    svc = approvals.ApprovalService(tmp_path, handlers={"grant": handler}, channels=[ch])
    yield drv, ch, svc, calls
    svc.stop()


def make(svc, sid=SID):
    return svc.create("grant", {"session_id": sid, "pid": 1, "proc_start": "1", "name": "w"}, {"branch": "main"},
                      "Action: git push (one time, no force)", ["Window: w", "Branch: main"])


# --- the contract ----------------------------------------------------------------------------------------------------
def test_shape(chan):
    drv, ch, svc, calls = chan
    assert isinstance(ch, ApprovalChannel)
    for attr in ("name", "via", "where", "label", "title", "asked_where"):
        assert isinstance(getattr(type(ch), attr), str) and getattr(type(ch), attr)
    assert isinstance(type(ch).ask_priority, int)
    st = ch.status()
    assert isinstance(st["available"], bool) and "reason" in st
    assert isinstance(ch.failing_since(time.time()), bool)


def test_not_set_up_and_self_check_section_hold_no_secret(chan):
    drv, ch, svc, calls = chan
    none, rep = type(ch).from_settings({}, {ch.name: None}, {})
    assert none is None and isinstance(rep, dict)
    for c in (None, ch):
        sec = type(ch).describe({}, c, rep)
        assert isinstance(sec, dict) and TOKEN not in repr(sec) and str(CHAT) not in repr(sec)


def test_ask_shows_the_same_request_and_approve_goes_through_decide(chan):
    drv, ch, svc, calls = chan
    r = make(svc)
    assert r["status"] == "pending" and r["reached"] == [ch.name] and r["channels"][ch.name] not in ("off", "")
    drv.answer(ch, r["request_id"], "approve")
    done = svc.wait(r["request_id"], 3)
    assert done["status"] == "approved" and done["decided_via"] == ch.via and calls == [r["request_id"]]
    assert drv.tidied(ch, done), "the channel shows the outcome / closes what it opened"
    assert ch.where in approvals.final_text(done)


def test_deny_does_nothing(chan):
    drv, ch, svc, calls = chan
    r = make(svc)
    drv.answer(ch, r["request_id"], "deny")
    done = svc.wait(r["request_id"], 3)
    assert done["status"] == "denied" and done["decided_via"] == ch.via and calls == []


def test_decided_elsewhere_is_tidied_and_a_late_answer_counts_for_nothing(chan):
    drv, ch, svc, calls = chan
    r = make(svc)
    assert svc.decide(r["request_id"], "approve", "elsewhere")[0] == "approved"
    rec = approvals.load(svc.root, r["request_id"])
    assert drv.tidied(ch, rec)
    drv.answer(ch, r["request_id"], "deny")
    time.sleep(0.05)
    assert approvals.load(svc.root, r["request_id"])["status"] == "approved" and calls == [r["request_id"]]


def test_tidy_up_is_idempotent_and_safe_for_unknown_requests(chan):
    drv, ch, svc, calls = chan
    ghost = {"request_id": "f" * 32, "status": "expired", "decided_via": "timeout", "match_code": "XXXX",
             "title": "t", "lines": [], "result": {}}
    ch.withdraw(ghost["request_id"])
    ch.finish(ghost)
    ch.finish(ghost)
    ch.stop()
    ch.stop()


# --- a third channel through the registry, ApprovalService unchanged ------------------------------------------------
def test_service_knows_no_channel_details():
    src = inspect.getsource(approvals.ApprovalService)
    for word in ("TelegramAPI", "zenity", "chat_id", "getUpdates", "gdbus", "callback"):
        assert word not in src, word


@pytest.fixture
def registered_pager(monkeypatch):
    monkeypatch.setattr(approval_channels, "REGISTRY", [*approval_channels.REGISTRY, PagerChannel])
    approvals.reset_for_tests()
    yield
    approvals.reset_for_tests()


def test_a_registered_third_channel_works_without_changing_the_service(registered_pager, tmp_path):
    env = {"FLEETDECK_TEST_PAGER": "1", "FLEETDECK_APPROVAL_CONFIG": str(tmp_path / "none.json")}
    svc, report = approvals.service(tmp_path, {"grant": lambda rec: {"ok": True, "note": "done"}}, env=env)
    try:
        assert svc is not None and [c.name for c in svc.channels] == ["pager"] and report["configured"] is True
        assert set(report["channels"]) == {"phone", "desktop", "pager"}
        r = make(svc)
        assert r["channels"] == {"phone": "off", "desktop": "off", "pager": "paged"} and r["reached"] == ["pager"]
        pager = svc.channel("pager")
        assert pager.press(r["request_id"], "approve")[0] == "approved"
        done = approvals.load(tmp_path, r["request_id"])
        assert done["decided_via"] == "pager" and "on the pager" in approvals.final_text(done)
        sections = approval_channels.describe(env, svc=svc)
        assert set(sections) == {"phone", "desktop", "pager"} and sections["pager"]["configured"] is True
    finally:
        svc.stop()
    assert approvals.service(tmp_path, {}, env={**env, "FLEETDECK_TEST_PAGER": "0"})[0] is None


def test_three_channels_at_once_first_answer_wins(tmp_path):
    tg, desk, pager = Telegram(), Desktop(), Pager()
    chans = [tg.make(), desk.make(), pager.make()]
    calls = []
    svc = approvals.ApprovalService(tmp_path, handlers={"grant": lambda rec: calls.append(1) or {"ok": True}},
                                    channels=chans)
    try:
        r = make(svc)
        assert r["reached"] == ["desktop", "phone", "pager"]  # by ask_priority
        go, outs = threading.Barrier(3), []

        def answer(fn):
            go.wait()
            outs.append(fn())

        ts = [threading.Thread(target=answer, args=(lambda: chans[2].press(r["request_id"], "approve")[0],)),
              threading.Thread(target=answer, args=(lambda: chans[0].handle_update(tg.api.press("a")),))]
        for t in ts:
            t.start()
        go.wait()
        for t in ts:
            t.join()
        desk.answer(chans[1], r["request_id"], "deny")
        rec = svc.wait(r["request_id"], 3)
        assert rec["status"] == "approved" and calls == [1] and sorted(outs).count("already_decided") == 1
        assert tg.tidied(chans[0], rec) and desk.tidied(chans[1], rec) and pager.tidied(chans[2], rec)
    finally:
        svc.stop()


def test_no_channel_reached_names_every_channel(tmp_path):
    svc = approvals.ApprovalService(tmp_path, handlers={}, channels=[PagerChannel(fail=True)])
    r = make(svc)
    assert r["status"] == "expired" and r["decided_via"] == "channel_error"
    assert "pager: failed (test)" in r["result"]["reason"]
