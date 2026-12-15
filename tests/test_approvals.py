"""Out-of-band approval (docs/oob-approval.md): request store, nonce handling, who may answer, expiry, double taps,
server restart, channel failures, the poller, configuration loading and secret handling. The Telegram Bot API is a
fake — nothing leaves the machine.

    uv run pytest tests/test_approvals.py
"""
import io
import json
import os
import stat
import sys
import tempfile
import threading
import time
import urllib.error
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-approvals-")).resolve()
os.environ.update(FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_PROJECTS_DIR=str(TMP / "p"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "r"), FLEETDECK_NO_FALLBACK="1",
                  FLEETDECK_APPROVAL_CONFIG=str(TMP / "cfg/approval-telegram.json"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fakes.fake_telegram import FakeAPI  # noqa: E402

from fleetdeck import approvals  # noqa: E402
from fleetdeck.approvals import ChannelError  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run

CHAT, OTHER = 7001, 7002
TOKEN = "123456789:AAH" + "x" * 32  # fake
CFG = {"token": TOKEN, "chat_id": CHAT, "user_id": CHAT, "source": "test"}
SID, SID2 = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


class Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    api, clock, calls = FakeAPI(approvals.ChannelError), Clock(), []

    def handler(rec):
        calls.append(rec["request_id"])
        return {"ok": True, "status": approvals.APPROVED, "note": "done"}

    svc = approvals.ApprovalService(tmp_path, CFG, api=api, handlers={"grant": handler, "close_window": handler},
                                    poll_timeout=0, clock=clock, sleep=lambda s: time.sleep(0.01))
    yield svc, api, clock, calls, tmp_path
    svc.stop()


def make(svc, sid=SID, kind="grant"):
    return svc.create(kind, {"session_id": sid, "pid": 1, "proc_start": "1", "name": "w"}, {"branch": "main"},
                      "Action: git push (one time, no force)", ["Window: w", "Branch: main"])


# --- creating a request ----------------------------------------------------------------------------------------------
def test_create_sends_buttons_and_stores_only_the_nonce_digest(env):
    svc, api, clock, calls, root = env
    r = make(svc)
    assert r["status"] == "pending" and r["message_id"] == api.sent[-1]["message_id"]
    f = root / "approvals" / f"{r['request_id']}.json"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600 and stat.S_IMODE((root / "approvals").stat().st_mode) == 0o700
    nonce = api.nonce()
    assert nonce not in f.read_text() and r["nonce_sha256"] == approvals.nonce_digest(nonce)
    kb = api.sent[-1]["keyboard"][0]
    assert [b["text"] for b in kb] == ["Approve", "Deny"] and all(len(b["callback_data"].encode()) <= 64 for b in kb)
    text = api.sent[-1]["text"]
    assert r["match_code"] in text and "git push" in text and "Approve by" in text and TOKEN not in text
    assert api.sent[-1]["chat_id"] == CHAT


# --- answers ---------------------------------------------------------------------------------------------------------
def test_approve_runs_the_action_once_and_a_double_tap_does_nothing(env):
    svc, api, clock, calls, root = env
    r = make(svc)
    assert svc.handle_update(api.press("a")) == "approved"
    assert svc.handle_update(api.press("a")) == "already_decided"  # double tap / second device
    assert svc.handle_update(api.press("d")) == "already_decided"
    assert calls == [r["request_id"]]
    rec = approvals.load(root, r["request_id"])
    assert rec["status"] == "approved" and rec["decided_via"] == "telegram"
    assert "✔ approved" in api.edits[-1][1] and api.edits[-1][0] == r["message_id"]
    assert api.answers[0][1].startswith("Approved") and "no longer open" in api.answers[1][1]


def test_deny_does_nothing_and_starts_a_cooldown(env):
    svc, api, clock, calls, root = env
    r = make(svc)
    assert svc.handle_update(api.press("d")) == "denied"
    assert calls == [] and approvals.load(root, r["request_id"])["status"] == "denied" and "✖ denied" in api.edits[-1][1]
    with pytest.raises(ValueError, match="denied this a moment ago"):
        make(svc)
    make(svc, sid=SID2)  # other windows aren't affected
    clock.t += approvals.DENY_COOLDOWN + 1
    make(svc)


def test_a_nonce_only_approves_its_own_request(env):
    svc, api, clock, calls, root = env
    a = make(svc, SID)
    b = make(svc, SID2)
    nonce_a = api.nonce(0)
    assert svc.handle_update(api.press("a", nonce=nonce_a, message_id=b["message_id"])) == "unknown"  # A's nonce on B's message
    assert approvals.load(root, b["request_id"])["status"] == "pending" and calls == []
    assert svc.handle_update(api.press("a", i=0)) == "approved"
    assert svc.handle_update(api.press("a", nonce=nonce_a, message_id=b["message_id"])) == "already_decided"  # used nonce
    assert calls == [a["request_id"]] and approvals.load(root, b["request_id"])["status"] == "pending"
    assert svc.handle_update(api.press("a", nonce="x" * 22, message_id=b["message_id"])) == "already_decided"  # unknown nonce


@pytest.mark.parametrize("chat, user", [(OTHER, CHAT), (CHAT, OTHER), (-100123, CHAT)])
def test_other_chats_and_users_are_ignored(env, chat, user):
    svc, api, clock, calls, root = env
    r = make(svc)
    assert svc.handle_update(api.press("a", chat=chat, user=user)) == "ignored"
    assert calls == [] and api.answers == [] and approvals.load(root, r["request_id"])["status"] == "pending"


@pytest.mark.parametrize("data", ["", "fd1:a:", "fd2:a:" + "x" * 22, "fd1:x:" + "x" * 22, "fd1:a:" + "x" * 22 + ":y", "fd1:a:" + "!" * 22, 5])
def test_malformed_callback_data(env, data):
    svc, api, clock, calls, root = env
    make(svc)
    assert svc.handle_update(api.press(data=data)) == "unknown" and calls == []


def test_non_callback_updates_are_ignored(env):
    svc, api, clock, calls, root = env
    make(svc)
    assert svc.handle_update({"update_id": 1, "message": {"text": "approve", "chat": {"id": CHAT}}}) == "ignored"
    assert svc.handle_update("junk") == "ignored"


def test_a_failing_action_is_reported_not_approved(env):
    svc, api, clock, calls, root = env
    svc.handlers["grant"] = lambda rec: {"ok": False, "reason": "the window closed"}
    r = make(svc)
    assert svc.handle_update(api.press("a")) == "failed"
    rec = approvals.load(root, r["request_id"])
    assert rec["status"] == "expired" and rec["decided_via"] == "not_done" and "window closed" in api.edits[-1][1]
    svc.handlers["grant"] = lambda rec: 1 / 0
    make(svc, SID2)
    assert svc.handle_update(api.press("a")) == "failed"


# --- expiry, restart, channel failures ----------------------------------------------------------------------------------
def test_expiry(env):
    svc, api, clock, calls, root = env
    r = make(svc)
    assert approvals.load(root, r["request_id"])["expires_at"] - clock.t == approvals.PENDING_TTL
    clock.t += approvals.PENDING_TTL + 1
    assert svc.handle_update(api.press("a")) == "already_decided" and calls == []  # pressed after expiry
    rec = approvals.load(root, r["request_id"])
    assert rec["status"] == "expired" and rec["decided_via"] == "timeout" and "expired (no answer)" in api.edits[-1][1]


def test_restart_expires_pending_requests_of_dead_servers_only(env):
    svc, api, clock, calls, root = env
    mine = make(svc, SID)
    dead = make(svc, SID2)
    approvals.update(root, dead["request_id"], owner_pid=2 ** 22 + 12345, owner_start="1")  # no such process
    assert svc.expire_orphans() == 1
    assert approvals.load(root, dead["request_id"])["decided_via"] == "restart"
    assert approvals.load(root, mine["request_id"])["status"] == "pending"
    assert "server restarted" in api.edits[-1][1]
    api.queue.append(api.press("a", i=1))
    svc.poll_once()
    assert calls == []  # a late press on the expired request does nothing
    # without a configured bot, startup still expires them (no message edit possible)
    other = make(svc, "33333333-3333-4333-8333-333333333333")
    approvals.update(root, other["request_id"], owner_pid=2 ** 22 + 12346, owner_start="1")
    assert [r["request_id"] for r in approvals.expire_orphans(root)] == [other["request_id"]]


def test_send_failure_expires_the_request_with_channel_error(env):
    svc, api, clock, calls, root = env
    api.fail_send = "URLError"
    r = make(svc)
    assert r["status"] == "expired" and r["decided_via"] == "channel_error" and "phone: failed (URLError)" in r["result"]["reason"]
    assert svc.status()["last_error"] == "URLError"


def test_a_group_chat_is_refused(env):
    svc, api, clock, calls, root = env
    api.chat = "group"
    r = make(svc)
    assert r["status"] == "expired" and r["decided_via"] == "channel_error" and api.sent == []


def test_poll_failure_until_expiry_is_a_channel_error(env):
    svc, api, clock, calls, root = env
    r = make(svc)
    api.fail_poll = "http 409"
    with pytest.raises(ChannelError):
        svc.poll_once()
    svc._error("http 409")
    clock.t += approvals.PENDING_TTL + 1
    svc.expire_due()
    assert approvals.load(root, r["request_id"])["decided_via"] == "channel_error"


def test_failing_since_orders_by_event_not_by_timestamp(env):
    """The fake clock is frozen, so a successful background poll and the later error carry the same timestamp; the
    order of events, not equal timestamps, decides whether the channel is failing (was flaky in CI)."""
    svc, api, clock, calls, root = env
    ch = svc.channel("phone")
    t = clock()
    ch.poll_once(timeout=0)  # the poller's successful round, at t
    ch._error("http 409")  # then the error, also at t
    assert ch.failing_since(t) is True
    ch.poll_once(timeout=0)  # recovered: a later success clears it, even at the same timestamp
    assert ch.failing_since(t) is False


def test_fake_auto_press_waits_until_the_message_is_recorded(env, monkeypatch):
    """The fake phone's auto-press must not land before the server has recorded the message's id — a real owner can't
    press a message before it exists. When the save was slow (CI), the press came first, was answered as unknown and
    the request stayed pending (test_close_window::test_force_with_phone_approval_closes was flaky)."""
    svc, api, clock, calls, root = env
    real_update = approvals.update

    def slow_update(r, rid, **fields):
        if "message_id" in fields:
            time.sleep(0.3)  # longer than the fake's press delay
        return real_update(r, rid, **fields)
    monkeypatch.setattr(approvals, "update", slow_update)
    api.svc, api.auto, api.delay = svc, "a", 0.0
    r = make(svc)
    end = time.monotonic() + 3  # real time: the fixture's clock is frozen, so svc.wait would never time out
    while approvals.load(root, r["request_id"])["status"] == approvals.PENDING and time.monotonic() < end:
        time.sleep(0.02)
    assert approvals.load(root, r["request_id"])["status"] != approvals.PENDING and calls == [r["request_id"]]


# --- limits ----------------------------------------------------------------------------------------------------------
def test_one_pending_per_window_and_three_in_total(env):
    svc, api, clock, calls, root = env
    first = make(svc, SID)
    second = make(svc, SID)  # replaces the first
    assert approvals.load(root, first["request_id"])["decided_via"] == "replaced" and "replaced" in api.edits[-1][1]
    assert svc.handle_update(api.press("a", i=0)) == "already_decided"
    make(svc, SID2)
    make(svc, "33333333-3333-4333-8333-333333333333")
    with pytest.raises(ValueError, match="already waiting"):
        make(svc, "44444444-4444-4444-8444-444444444444")
    make(svc, SID)  # replacing a pending one is still allowed
    assert approvals.load(root, second["request_id"])["status"] == "expired"


# --- poller and waiting ------------------------------------------------------------------------------------------------
def test_poller_delivers_the_answer_to_a_waiting_call_and_stops(tmp_path):
    api, calls = FakeAPI(approvals.ChannelError), []
    svc = approvals.ApprovalService(tmp_path, CFG, api=api, poll_timeout=0, sleep=lambda s: time.sleep(0.01),
                                    handlers={"grant": lambda rec: calls.append(1) or {"ok": True}})
    r = make(svc)
    threading.Timer(0.2, lambda: api.queue.append(api.press("a"))).start()  # the poller sleeps 0.5 s after an empty poll
    done = svc.wait(r["request_id"], 5)
    assert done["status"] == "approved" and calls == [1]
    for _ in range(200):
        if not svc.polling:
            break
        time.sleep(0.01)
    assert not svc.polling and svc.status()["last_poll_ok"] is not None
    off = tmp_path / "approvals/offset"
    assert int(off.read_text()) == api.uid + 1 and stat.S_IMODE(off.stat().st_mode) == 0o600


def test_wait_returns_pending_when_time_runs_out(env):
    svc, api, clock, calls, root = env
    svc.poll_timeout = 0
    r = make(svc)
    svc2 = approvals.ApprovalService(root, CFG, api=api)  # a real clock for the wait itself
    assert svc2.wait(r["request_id"], 0.05)["status"] == "pending"


# --- Telegram client: secrets never in errors ----------------------------------------------------------------------
def test_api_errors_carry_no_url_or_token():
    def http_error(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 409, "Conflict", {}, io.BytesIO(b""))

    def url_error(req, timeout):
        raise urllib.error.URLError(f"failed {req.full_url}")

    for opener, kind in ((http_error, "http 409"), (url_error, "URLError")):
        with pytest.raises(ChannelError) as e:
            approvals.TelegramAPI(TOKEN, opener).call("getUpdates", {})
        assert str(e.value) == kind and TOKEN not in repr(e.value) and e.value.__cause__ is None


def test_api_request_shape():
    seen = []

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout):
        seen.append(req)
        return Resp(json.dumps({"ok": True, "result": {"message_id": 9}}).encode())

    api = approvals.TelegramAPI(TOKEN, opener)
    assert api.send(CHAT, "hi", approvals.keyboard("n" * 22)) == 9
    body = json.loads(seen[-1].data)
    assert seen[-1].get_method() == "POST" and seen[-1].full_url.endswith("/sendMessage")
    assert "parse_mode" not in body and body["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "fd1:a:" + "n" * 22
    api.updates(5, 25)
    body = json.loads(seen[-1].data)
    assert body == {"timeout": 25, "allowed_updates": ["callback_query"], "offset": 5}


# --- webhook: a bot with a webhook is not a dedicated approval bot (§17) ------------------------------------------------
HOOK_URL = "https://hc.example.invalid/secret-path"  # fake


def test_api_webhook_info_keeps_no_url():
    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    for url, active in ((HOOK_URL, True), ("", False)):
        seen = []

        def opener(req, timeout, url=url, seen=seen):
            seen.append(req)
            return Resp(json.dumps({"ok": True, "result": {"url": url, "pending_update_count": 0}}).encode())
        assert approvals.TelegramAPI(TOKEN, opener).webhook_active() is active
        assert seen[-1].full_url.endswith("/getWebhookInfo")


def test_webhook_makes_the_phone_unusable(env, monkeypatch):
    svc, api, clock, calls, root = env
    api.webhook = True  # the fake has no deleteWebhook: removing it would fail the test
    monkeypatch.setattr(approvals._channels.telegram, "WEBHOOK_CHECK_EVERY", 0)
    ch = svc.channel("phone")
    st = ch.status()
    assert st["available"] is False and st["reason"] == "webhook active, unusable" and st["webhook"] == "active"
    r = make(svc)
    assert r["status"] == "expired" and r["decided_via"] == "channel_error" and api.sent == []
    assert "webhook active, unusable" in r["result"]["reason"]


def test_webhook_check_is_cached_and_repeated(env, monkeypatch):
    svc, api, clock, calls, root = env
    ch = svc.channel("phone")
    for _ in range(5):
        assert ch.status()["available"] is True and ch.status()["webhook"] == "none"
    assert api.webhook_checks == 1
    api.webhook = True  # set later, e.g. by another service
    monkeypatch.setattr(approvals._channels.telegram, "WEBHOOK_CHECK_EVERY", 0)
    assert ch.status()["available"] is False
    api.webhook = False
    assert ch.status()["available"] is True  # removed by the owner: usable again without a restart


def test_failed_webhook_check_keeps_the_last_answer(env, monkeypatch):
    svc, api, clock, calls, root = env
    ch = svc.channel("phone")
    assert ch.status()["webhook"] == "none"
    monkeypatch.setattr(approvals._channels.telegram, "WEBHOOK_CHECK_EVERY", 0)
    api.fail_send = "URLError"
    assert ch.status()["webhook"] == "none" and ch.status()["available"] is True
    api.webhook, api.fail_send = True, None
    assert ch.status()["webhook"] == "active"
    api.fail_send = "URLError"
    assert ch.status()["available"] is False


def test_get_updates_conflict_reports_the_same_state(env):
    svc, api, clock, calls, root = env
    ch = svc.channel("phone")
    assert ch.status()["available"] is True
    api.fail_poll = "http 409"
    with pytest.raises(ChannelError):
        svc.poll_once()
    st = ch.status()
    assert st["available"] is False and st["reason"] == "webhook active, unusable"
    assert st["webhook"] == "active (getUpdates 409 Conflict)"


def test_webhook_in_build_report_and_self_check_section(tmp_path):
    api = FakeAPI(ChannelError)
    api.webhook = True
    chans, reports = approvals._channels.build({}, given={"phone": {"cfg": CFG, "api": api}})
    assert reports["phone"]["available"] is False and reports["phone"]["reason"] == "webhook active, unusable"
    sec = approvals._channels.telegram.TelegramChannel.describe({}, chans[0], reports["phone"])
    assert sec["available"] is False and sec["webhook"] == "active" and "separate bot" in sec["note"]
    assert HOOK_URL not in json.dumps(sec) and TOKEN not in json.dumps(sec)


# --- configuration -----------------------------------------------------------------------------------------------------
def _cfg_file(tmp_path, data, mode=0o600, dmode=0o700):
    d = tmp_path / "cfg"
    d.mkdir(exist_ok=True)
    d.chmod(dmode)
    f = d / "approval-telegram.json"
    f.write_text(json.dumps(data))
    f.chmod(mode)
    return {"FLEETDECK_APPROVAL_CONFIG": str(f)}


def test_config_from_file_with_permission_checks(tmp_path):
    env = _cfg_file(tmp_path, {"token": TOKEN, "chat_id": CHAT})
    cfg, rep = approvals.load_config(env)
    assert cfg == {"token": TOKEN, "chat_id": CHAT, "user_id": CHAT, "source": "file"}
    assert rep == {"configured": True, "source": "file", "problem": None}
    env = _cfg_file(tmp_path, {"token": TOKEN, "chat_id": CHAT}, mode=0o644)
    cfg, rep = approvals.load_config(env)
    assert cfg is None and "needs 600" in rep["problem"]
    env = _cfg_file(tmp_path, {"token": TOKEN, "chat_id": CHAT}, dmode=0o777)
    assert "folder writable" in approvals.load_config(env)[1]["problem"]
    (tmp_path / "cfg").chmod(0o700)


@pytest.mark.parametrize("data, why", [
    ({"token": "nope", "chat_id": CHAT}, "token"), ({"token": TOKEN}, "chat_id"),
    ({"token": TOKEN, "chat_id": -1001234}, "private chat"), ({"token": TOKEN, "chat_id": CHAT, "user_id": "x"}, "user_id"),
])
def test_bad_config_values(tmp_path, data, why):
    cfg, rep = approvals.load_config(_cfg_file(tmp_path, data))
    assert cfg is None and why in rep["problem"] and TOKEN not in json.dumps(rep)


def test_config_from_environment_and_file_precedence(tmp_path):
    env = {"FLEETDECK_APPROVAL_CONFIG": str(tmp_path / "missing.json"),
           approvals.ENV_TOKEN: TOKEN, approvals.ENV_CHAT: str(CHAT), approvals.ENV_USER: str(CHAT + 1)}
    cfg, rep = approvals.load_config(env)
    assert cfg["source"] == "environment" and cfg["user_id"] == CHAT + 1
    env.update(_cfg_file(tmp_path, {"token": "bad"}))
    assert approvals.load_config(env)[0] is None  # the file wins, even a broken one
    assert approvals.load_config({"FLEETDECK_APPROVAL_CONFIG": str(tmp_path / "missing.json")}) == \
        (None, {"configured": False, "source": None, "problem": None})


def test_render_strips_control_characters():
    rec, _ = approvals.new_request("grant", {"session_id": SID}, {}, ["Window: a\x1b[31mred\nnext"], "T‮itle")
    text = approvals.render(rec)
    assert "\x1b" not in text and "‮" not in text and "Window: a [31mred next" in text


# --- phone and desktop together (D10): first answer wins, the other channel is tidied up -----------------------------
from fakes.fake_desktop import FakeDesktop  # noqa: E402


@pytest.fixture
def both(tmp_path):
    api, desk, calls = FakeAPI(approvals.ChannelError), FakeDesktop(), []

    def handler(rec):
        calls.append(rec["request_id"])
        time.sleep(0.01)
        return {"ok": True, "status": approvals.APPROVED, "note": "done"}

    svc = approvals.ApprovalService(tmp_path, CFG, api=api, handlers={"grant": handler, "close_window": handler},
                                    poll_timeout=0, sleep=lambda s: time.sleep(0.01), desktop=desk, dialog_poll=0.01)
    yield svc, api, desk, calls, tmp_path
    svc.stop()


def _until(cond, seconds=3.0):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def test_both_channels_show_the_same_request(both):
    svc, api, desk, calls, root = both
    r = make(svc)
    assert r["channels"] == {"phone": "sent", "desktop": "shown"}
    shown, seconds = desk.shown[-1]
    assert shown["match_code"] == r["match_code"] and r["match_code"] in api.sent[-1]["text"]
    assert approvals.render(shown) == api.sent[-1]["text"]  # same lines: window, action, branch, expiry
    assert 0 < seconds <= approvals.PENDING_TTL


def test_desktop_answers_first(both):
    svc, api, desk, calls, root = both
    r = make(svc)
    desk.press("a")
    done = svc.wait(r["request_id"], 3)
    assert done["status"] == "approved" and done["decided_via"] == "desktop" and calls == [r["request_id"]]
    assert _until(lambda: any("approved on the desktop" in t for _, t in api.edits))  # phone message edited
    assert svc.handle_update(api.press("a")) == "already_decided" and calls == [r["request_id"]]


def test_desktop_deny(both):
    svc, api, desk, calls, root = both
    r = make(svc)
    desk.press("d")
    assert svc.wait(r["request_id"], 3)["status"] == "denied" and calls == []
    assert _until(lambda: any("denied on the desktop" in t for _, t in api.edits))


def test_phone_answers_first_and_the_dialog_is_closed(both):
    svc, api, desk, calls, root = both
    r = make(svc)
    assert svc.handle_update(api.press("a")) == "approved"
    assert desk.procs[-1].terminated and approvals.load(root, r["request_id"])["decided_via"] == "telegram"
    assert calls == [r["request_id"]]


def test_simultaneous_answers_count_once(both):
    svc, api, desk, calls, root = both
    for i in range(15):
        calls.clear()
        sid = f"{i:08d}-1111-4111-8111-111111111111"
        r = make(svc, sid)
        upd = api.press("a" if i % 2 else "d")
        go = threading.Barrier(3)
        outs = []

        def phone(go=go, outs=outs, upd=upd):
            go.wait()
            outs.append(svc.handle_update(upd))

        def desktop(go=go, outs=outs, rid=r["request_id"]):
            go.wait()
            outs.append(svc.decide(rid, "approve", "desktop")[0])

        ts = [threading.Thread(target=phone), threading.Thread(target=desktop)]
        for t in ts:
            t.start()
        go.wait()
        for t in ts:
            t.join()
        rec = approvals.load(root, r["request_id"])
        assert sorted(outs).count("already_decided") == 1, outs
        assert rec["status"] in ("approved", "denied") and len(calls) == (1 if rec["status"] == "approved" else 0)


def test_locked_screen_uses_the_phone_only(both):
    svc, api, desk, calls, root = both
    desk.locked_value = True
    r = make(svc)
    assert r["channels"] == {"phone": "sent", "desktop": "skipped (screen locked)"} and desk.shown == []
    assert svc.handle_update(api.press("a")) == "approved"


def test_unknown_lock_state_still_shows_the_dialog(both):
    svc, api, desk, calls, root = both
    desk.locked_value = None
    assert make(svc)["channels"]["desktop"] == "shown"


def test_desktop_only_without_a_bot(tmp_path):
    desk, calls = FakeDesktop(), []
    svc = approvals.ApprovalService(tmp_path, None, desktop=desk, dialog_poll=0.01,
                                    handlers={"grant": lambda rec: calls.append(1) or {"ok": True}})
    try:
        r = make(svc)
        assert r["channels"] == {"phone": "off", "desktop": "shown"} and not svc.polling
        desk.press("a")
        assert svc.wait(r["request_id"], 3)["status"] == "approved" and calls == [1]
        r = make(svc, SID2)
        desk.press("timeout")  # the dialog's own timeout (exit 5) at the end of the 120 s
        svc.clock = lambda: time.time() + approvals.PENDING_TTL + 1
        assert svc.wait(r["request_id"], 3)["status"] == "expired"
    finally:
        svc.stop()


@pytest.mark.parametrize("desk_kw, why", [({"locked": True}, "skipped (screen locked)"), ({"fail_show": True}, "failed"),
                                          ({"available": False}, "unavailable")])
def test_desktop_only_and_it_cant_ask(tmp_path, desk_kw, why):
    svc = approvals.ApprovalService(tmp_path, None, desktop=FakeDesktop(**desk_kw), handlers={})
    r = make(svc)
    assert r["status"] == "expired" and r["decided_via"] == "channel_error" and why in r["result"]["reason"]


def test_a_killed_dialog_without_a_phone_expires(tmp_path):
    desk = FakeDesktop()
    svc = approvals.ApprovalService(tmp_path, None, desktop=desk, dialog_poll=0.01, handlers={})
    r = make(svc)
    desk.press(-9)
    assert svc.wait(r["request_id"], 3)["decided_via"] == "channel_error"


def test_expiry_closes_the_dialog(both):
    svc, api, desk, calls, root = both
    make(svc)
    svc.clock = lambda: time.time() + approvals.PENDING_TTL + 1
    svc.expire_due()
    assert desk.procs[-1].terminated and "expired (no answer)" in api.edits[-1][1]


def test_no_channel_at_all_means_no_service(monkeypatch):
    approvals.reset_for_tests()
    svc, rep = approvals.service(TMP, {}, desktop=FakeDesktop(available=False),
                                 env={"FLEETDECK_APPROVAL_CONFIG": str(TMP / "missing.json")})
    assert svc is None and rep["configured"] is False
    svc, rep = approvals.service(TMP, {}, desktop=FakeDesktop(), env={"FLEETDECK_APPROVAL_CONFIG": str(TMP / "missing.json")})
    assert svc is not None and not svc.phone and svc.desktop is not None
    approvals.reset_for_tests()


# --- the real DesktopChannel with fake programs ----------------------------------------------------------------------------
class Run:
    def __init__(self, outputs):
        self.outputs, self.calls = list(outputs), []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        out = self.outputs.pop(0) if self.outputs else (1, "")
        if isinstance(out, Exception):
            raise out
        return type("R", (), {"returncode": out[0], "stdout": out[1]})()


ENVD = {"WAYLAND_DISPLAY": "wayland-0", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1/bus"}


def test_desktop_status(monkeypatch):
    monkeypatch.delenv("FLEETDECK_APPROVAL_DESKTOP", raising=False)
    have = {"zenity": "/usr/bin/zenity", "gdbus": "/usr/bin/gdbus"}
    ch = approvals.DesktopChannel(lambda: ENVD, which=have.get)
    assert ch.status() == {"available": True, "reason": None, "lock_detection": "gdbus"}
    assert "not installed" in approvals.DesktopChannel(lambda: ENVD, which=lambda p: None).status()["reason"]
    assert "graphical" in approvals.DesktopChannel(lambda: {"DBUS_SESSION_BUS_ADDRESS": "x"}, which=have.get).status()["reason"]
    assert "session bus" in approvals.DesktopChannel(lambda: {"DISPLAY": ":0"}, which=have.get).status()["reason"]
    monkeypatch.setenv("FLEETDECK_APPROVAL_DESKTOP", "off")
    assert "turned off" in ch.status()["reason"]


@pytest.mark.parametrize("outputs, want", [
    ([(0, "(true,)\n")], True), ([(0, "(false,)")], False),
    ([(1, ""), (0, "(true,)")], True),  # no GNOME screensaver → freedesktop's
    ([(1, ""), (1, "")], None), ([OSError("x"), (1, "")], None),
])
def test_lock_detection(outputs, want):
    run = Run(outputs)
    ch = approvals.DesktopChannel(lambda: ENVD, which=lambda p: "/usr/bin/" + p, run=run)
    assert ch.locked() is want
    assert run.calls[0][:3] == ["gdbus", "call", "--session"] and "org.gnome.ScreenSaver.GetActive" in run.calls[0]
    assert approvals.DesktopChannel(lambda: ENVD, which=lambda p: None).locked() is None


def test_dialog_command():
    seen = {}

    def popen(cmd, **kw):
        seen.update(cmd=cmd, kw=kw)
        return object()

    ch = approvals.DesktopChannel(lambda: ENVD, which=lambda p: "/usr/bin/" + p, popen=popen)
    rec, _ = approvals.new_request("grant", {"session_id": SID}, {}, ["Branch: <b>main</b>"], "Action: git push")
    ch.show(rec, 118.7)
    cmd = seen["cmd"]
    assert cmd[:2] == ["zenity", "--question"] and f"--title=fleetdeck approval {rec['match_code']}" in cmd
    assert "--default-cancel" in cmd and "--ok-label=Approve" in cmd and "--timeout=118" in cmd
    text = next(c for c in cmd if c.startswith("--text="))
    assert "&lt;b&gt;main&lt;/b&gt;" in text and rec["match_code"] in text  # names can't inject markup
    assert seen["kw"]["env"] == ENVD and seen["kw"]["start_new_session"] is True
