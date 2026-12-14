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
    assert r["status"] == "expired" and r["decided_via"] == "channel_error" and "sending failed" in r["result"]["reason"]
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
