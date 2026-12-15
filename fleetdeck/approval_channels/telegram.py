"""The phone channel: a dedicated Telegram bot (docs/oob-approval.md §5–§7, §17).

Secrets (bot token, chat id) are read from a 0600 file or the environment, kept in memory, and never written to
results, logs or exception texts: every Bot API call goes through `TelegramAPI.call`, which reports failures as
`ChannelError("http 409")` / `ChannelError("URLError")` and nothing more. Answers are read by long-polling getUpdates
(outbound only, no inbound port) while a request is pending.

A bot with a webhook can't be read with getUpdates, and the webhook may belong to another service of the owner, so
the channel checks getWebhookInfo at start and every WEBHOOK_CHECK_EVERY seconds after (also on a getUpdates 409
Conflict) and stays unused while a webhook is set. It never deletes the webhook and never reports its URL.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from fleetdeck import approvals as core
from fleetdeck.approval_channels.base import ChannelError

POLL_TIMEOUT = 25          # getUpdates long-poll seconds
WEBHOOK_CHECK_EVERY = 300  # seconds between getWebhookInfo checks
WEBHOOK_UNUSABLE = "webhook active, unusable"
CALLBACK_PREFIX = "fd1"
_TOKEN_RE = re.compile(r"^\d{3,20}:[A-Za-z0-9_-]{20,100}$")
_CB_RE = re.compile(r"^fd1:([ad]):([A-Za-z0-9_-]{16,43})$")

ENV_TOKEN, ENV_CHAT, ENV_USER = ("FLEETDECK_APPROVAL_TELEGRAM_TOKEN", "FLEETDECK_APPROVAL_TELEGRAM_CHAT_ID",
                                 "FLEETDECK_APPROVAL_TELEGRAM_USER_ID")
ENV_FILE = "FLEETDECK_APPROVAL_CONFIG"


# ── configuration ────────────────────────────────────────────────────────────────────────────────────────────────
def default_config_path(env=os.environ) -> Path:
    return Path(env.get(ENV_FILE) or Path.home() / ".config/fleetdeck/approval-telegram.json").expanduser()


def _file_refusal(p: Path) -> str | None:
    """Why the config file can't be trusted (it holds the power to approve), or None."""
    try:
        st, dst = p.stat(), p.parent.stat()
    except OSError as e:
        return f"can't read ({type(e).__name__})"
    if not stat.S_ISREG(st.st_mode):
        return "not a regular file"
    if st.st_uid != os.getuid() or dst.st_uid != os.getuid():
        return "file or folder not owned by you"
    if st.st_mode & 0o077:
        return f"file mode {stat.S_IMODE(st.st_mode):o}: readable or writable by others (needs 600)"
    if dst.st_mode & 0o022:
        return "folder writable by group or others"
    if st.st_size > 4096:
        return "larger than 4 KiB"
    return None


def _as_id(v) -> int | None:
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return None
    return n if n != 0 else None


def load_config(env=os.environ) -> tuple[dict | None, dict]:
    """→ (config or None, report). The config dict holds the secrets; the report never does.
    Sources: the file (default ~/.config/fleetdeck/approval-telegram.json, or FLEETDECK_APPROVAL_CONFIG) if it exists —
    then the environment is not used — else FLEETDECK_APPROVAL_TELEGRAM_TOKEN / _CHAT_ID (/ _USER_ID)."""
    p = default_config_path(env)
    if p.exists():
        why = _file_refusal(p)
        if why:
            return None, {"configured": False, "source": "file", "problem": f"config file refused: {why}"}
        try:
            raw = json.loads(p.read_text())
        except (OSError, ValueError):
            return None, {"configured": False, "source": "file", "problem": "config file is not valid JSON"}
        if not isinstance(raw, dict):
            return None, {"configured": False, "source": "file", "problem": "config file must hold a JSON object"}
        token, chat, user, source = raw.get("token"), raw.get("chat_id"), raw.get("user_id"), "file"
    elif env.get(ENV_TOKEN) or env.get(ENV_CHAT):
        token, chat, user, source = env.get(ENV_TOKEN), env.get(ENV_CHAT), env.get(ENV_USER), "environment"
    else:
        return None, {"configured": False, "source": None, "problem": None}
    if not isinstance(token, str) or not _TOKEN_RE.match(token.strip()):
        return None, {"configured": False, "source": source, "problem": "bot token missing or malformed"}
    chat_id = _as_id(chat)
    if chat_id is None or chat_id < 0:
        return None, {"configured": False, "source": source,
                      "problem": "chat_id missing or not a private chat (group and channel ids are negative)"}
    user_id = _as_id(user) if user not in (None, "") else chat_id
    if user_id is None or user_id < 0:
        return None, {"configured": False, "source": source, "problem": "user_id malformed"}
    return ({"token": token.strip(), "chat_id": chat_id, "user_id": user_id, "source": source},
            {"configured": True, "source": source, "problem": None})


# ── Telegram Bot API ─────────────────────────────────────────────────────────────────────────────────────────────
class TelegramAPI:
    BASE = "https://api.telegram.org"

    def __init__(self, token: str, opener: Callable | None = None):
        self._token, self._opener = token, opener

    def _open(self, req, timeout):
        return (self._opener or urllib.request.urlopen)(req, timeout=timeout)  # looked up per call: tests block it

    def call(self, method: str, payload: dict, timeout: float = 15) -> object:
        req = urllib.request.Request(f"{self.BASE}/bot{self._token}/{method}", method="POST",
                                     data=json.dumps(payload, ensure_ascii=False).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with self._open(req, timeout=timeout) as r:
                body = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raise ChannelError(f"http {e.code}") from None
        except Exception as e:  # noqa: BLE001 — URLError, timeouts, bad JSON: the text may contain the URL
            raise ChannelError(type(e).__name__) from None
        if not isinstance(body, dict) or not body.get("ok"):
            raise ChannelError("api error")
        return body.get("result")

    def send(self, chat_id: int, text: str, keyboard: list | None = None) -> int:
        p = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        if keyboard:
            p["reply_markup"] = {"inline_keyboard": keyboard}
        res = self.call("sendMessage", p)
        return int(res["message_id"]) if isinstance(res, dict) and "message_id" in res else 0

    def edit(self, chat_id: int, message_id: int, text: str) -> None:
        self.call("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": text,
                                      "disable_web_page_preview": True, "reply_markup": {"inline_keyboard": []}})

    def answer(self, callback_id: str, text: str) -> None:
        self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:190]})

    def updates(self, offset: int | None, timeout: int) -> list:
        p = {"timeout": timeout, "allowed_updates": ["callback_query"]}
        if offset is not None:
            p["offset"] = offset
        res = self.call("getUpdates", p, timeout=timeout + 15)
        return res if isinstance(res, list) else []

    def webhook_active(self) -> bool:
        """Whether the bot has a webhook set (getWebhookInfo url non-empty). The URL itself is not kept."""
        res = self.call("getWebhookInfo", {})
        return bool(isinstance(res, dict) and res.get("url"))

    def chat_type(self, chat_id: int) -> str | None:
        res = self.call("getChat", {"chat_id": chat_id})
        return res.get("type") if isinstance(res, dict) else None


def keyboard(nonce: str) -> list:
    return [[{"text": "Approve", "callback_data": f"{CALLBACK_PREFIX}:a:{nonce}"},
             {"text": "Deny", "callback_data": f"{CALLBACK_PREFIX}:d:{nonce}"}]]


def parse_callback(data) -> tuple[str, str] | None:
    """'fd1:a:<nonce>' → ("approve", nonce); 'fd1:d:<nonce>' → ("deny", nonce); anything else → None."""
    m = _CB_RE.match(data) if isinstance(data, str) else None
    if not m:
        return None
    return ("approve" if m.group(1) == "a" else "deny"), m.group(2)


# ── webhook state, per bot (process-wide: the channel objects are rebuilt on every check) ─────────────────────────────
_webhooks: dict = {}
_webhooks_lock = threading.Lock()


def _bot_key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:16]


def reset_webhook_state() -> None:
    with _webhooks_lock:
        _webhooks.clear()


# ── the channel ──────────────────────────────────────────────────────────────────────────────────────────────────
class TelegramChannel:
    """Approve/Deny buttons in a private chat with the dedicated approval bot."""

    name, via, where, label = "phone", "telegram", "on the phone", "phone"
    title = "the approval bot"              # in "neither … nor …"
    asked_where = "on their phone"           # in "The owner was asked … to approve"
    ask_priority = 1                         # after the dialog: a network message may take a moment

    def __init__(self, cfg: dict, api=None, poll_timeout: int = POLL_TIMEOUT,
                 sleep: Callable[[float], None] = time.sleep):
        self.cfg = cfg
        self.api = api or TelegramAPI(cfg["token"])
        self.poll_timeout, self.sleep = poll_timeout, sleep
        self.hub = None
        self._thread: threading.Thread | None = None
        self._tlock = threading.Lock()
        self._chat_checked = False
        self.last_poll_ok: float | None = None
        self.last_error: str | None = None
        # whether the latest poll outcome was an error — kept as an event order, not compared by timestamp: a success
        # and an error can share a timestamp (coarse or frozen clock), and then "<" between them can't tell the order
        self._failing = False
        self.last_error_at: float | None = None
        self.polling = False
        self._key = _bot_key(str(cfg.get("token", "")))

    @classmethod
    def from_settings(cls, env, given: dict, tuning: dict):
        """given["phone"] = {"cfg", "api"} (explicit; cfg None = off), else the config file / environment."""
        if "phone" in given:
            g = given["phone"] or {}
            cfg, report = g.get("cfg"), {"configured": g.get("cfg") is not None, "source": "given", "problem": None}
        else:
            cfg, report = core.load_config(env)  # through the core's name: the seam tests patch
            g = {}
        if cfg is None:
            return None, report
        ch = cls(cfg, api=g.get("api"), **{k: tuning[k] for k in ("poll_timeout", "sleep") if k in tuning})
        st = ch.status()
        if not st["available"]:
            report = {**report, "available": False, "reason": st["reason"]}
        return ch, report

    @classmethod
    def describe(cls, env, ch, report: dict) -> dict:
        """The self_check section: configured or not and why, where the file is, which variables are set (never
        their values), and the poller while running."""
        path = str(default_config_path(env)).replace(str(Path.home()), "~", 1)
        out = {"configured": report["configured"], "source": report["source"], "config_file": path,
               **({"problem": report["problem"]} if report.get("problem") else {}),
               "env_vars": {k: ("set" if env.get(k) else "not set") for k in (ENV_TOKEN, ENV_CHAT, ENV_USER)}}
        if ch is not None:
            st = ch.status()
            out["available"] = st["available"]
            if st["reason"]:
                out["reason"] = st["reason"]
            out.update({k: st[k] for k in ("webhook", "webhook_checked_at", "poller", "last_poll_ok", "last_error",
                                           "last_error_at")})
            if st["webhook"] == "active":
                out["note"] = ("The bot has a webhook, so it isn't a dedicated approval bot and can't be used. fleetdeck "
                               "doesn't remove it (another service may rely on it): use a separate bot (§17).")
        return out

    # -- contract
    def attach(self, hub) -> None:
        self.hub = hub

    def status(self) -> dict:
        def iso(t):
            return None if t is None else time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))
        w = self.webhook()
        active = w["active"] is True
        return {"available": not active, "reason": WEBHOOK_UNUSABLE if active else None,
                "webhook": {True: "active", False: "none", None: "unknown"}[w["active"]]
                           + (f" ({w['source']})" if active and w["source"] != "getWebhookInfo" else ""),
                "webhook_checked_at": iso(w["checked_at"]) if w["checked_at"] else None,
                "poller": "polling" if self.polling else "idle",
                "last_poll_ok": iso(self.last_poll_ok), "last_error": self.last_error,
                "last_error_at": iso(self.last_error_at)}

    def webhook(self, force: bool = False) -> dict:
        """{"active": True/False/None (unknown), "source", "checked_at", "error"} for this bot, from getWebhookInfo at
        most every WEBHOOK_CHECK_EVERY seconds. A failed check keeps the last known answer."""
        now = time.time()
        with _webhooks_lock:
            cur = _webhooks.get(self._key)
        if cur and not force and now - cur["checked_at"] < WEBHOOK_CHECK_EVERY:
            return cur
        check = getattr(self.api, "webhook_active", None)
        try:
            if check is None:
                raise ChannelError("not supported")
            new = {"active": bool(check()), "source": "getWebhookInfo", "checked_at": now, "error": None}
        except ChannelError as e:
            new = {"active": cur["active"] if cur else None, "source": cur["source"] if cur else None,
                   "checked_at": now, "error": str(e)}
        if new["active"] and not (cur and cur["active"]):
            core._log("approval_webhook_active", source=new["source"])
        with _webhooks_lock:
            _webhooks[self._key] = new
        return new

    def _conflict(self) -> None:
        """getUpdates answered 409: a webhook is set (or another program reads this bot's updates)."""
        with _webhooks_lock:
            was = _webhooks.get(self._key)
            _webhooks[self._key] = {"active": True, "source": "getUpdates 409 Conflict", "checked_at": time.time(),
                                    "error": None}
        if not (was and was["active"]):
            core._log("approval_webhook_active", source="getUpdates 409 Conflict")

    def ask(self, rec: dict, nonce: str) -> tuple[bool, str]:
        if self.webhook()["active"]:
            return False, f"failed ({WEBHOOK_UNUSABLE})"
        try:
            if not self._chat_checked:
                if self.api.chat_type(self.cfg["chat_id"]) != "private":
                    raise ChannelError("not a private chat")
                self._chat_checked = True
            mid = self.api.send(self.cfg["chat_id"], core.render(rec), keyboard(nonce))
        except ChannelError as e:
            self._error(str(e))
            core._log("approval_send_failed", request_id=rec["request_id"], error=str(e))
            return False, f"failed ({e})"
        core.update(self.hub.root, rec["request_id"], message_id=mid)
        self.ensure_polling()
        return True, "sent"

    def withdraw(self, rid: str) -> None:
        pass  # the message is edited with the outcome in finish()

    def finish(self, rec: dict) -> None:
        if rec.get("message_id"):
            try:
                self.api.edit(self.cfg["chat_id"], int(rec["message_id"]), core.final_text(rec))
            except ChannelError as e:
                core._log("approval_edit_failed", request_id=rec["request_id"], error=str(e))

    def failing_since(self, t: float) -> bool:
        return self._failing and self.last_error_at is not None and self.last_error_at >= t

    def stop(self) -> None:
        pass  # the poller checks hub.stopped()

    # -- helpers
    def _error(self, kind: str) -> None:
        self.last_error, self.last_error_at, self._failing = kind, self.hub.clock(), True

    def _offset_file(self) -> Path:
        return core.approvals_dir(self.hub.root) / "offset"

    def _offset(self) -> int | None:
        try:
            return int(self._offset_file().read_text().strip())
        except (OSError, ValueError):
            return None

    def _set_offset(self, n: int) -> None:
        d = core._ensure(self.hub.root)
        tmp = d / f"offset.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, str(n).encode())
        finally:
            os.close(fd)
        os.rename(tmp, self._offset_file())

    # -- polling (option B: only while a request is pending)
    def ensure_polling(self) -> None:
        with self._tlock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._poll_loop, daemon=True, name="fleetdeck-approvals")
            self._thread.start()

    def poll_once(self, timeout: int | None = None) -> int:
        """One getUpdates round. → number of updates handled. Raises ChannelError."""
        try:
            ups = self.api.updates(self._offset(), self.poll_timeout if timeout is None else timeout)
        except ChannelError as e:
            if str(e) == "http 409" and not (self.hub and self.hub.stopped()):
                self._conflict()
            raise
        self.last_poll_ok, self._failing = self.hub.clock(), False
        n = 0
        for u in ups:
            uid = u.get("update_id") if isinstance(u, dict) else None
            if isinstance(uid, int):
                self._set_offset(uid + 1)  # acknowledged at the next getUpdates, even if handling fails
            try:
                self.handle_update(u)
            except Exception as e:  # noqa: BLE001 — one bad update must not stop the poller
                core._log("approval_update_error", error=type(e).__name__)
            n += 1
        return n

    def _poll_loop(self) -> None:
        self.polling = True
        backoff = 2.0
        hub = self.hub
        try:
            while not hub.stopped():
                hub.expire_due()
                if not hub.pending():
                    try:
                        self.poll_once(timeout=0)  # acknowledge what was handled; answer late presses with "expired"
                    except ChannelError:
                        pass
                    if not hub.pending():
                        return
                try:
                    t0 = time.monotonic()
                    nxt = min((float(r.get("expires_at", 0)) for r in hub.pending()), default=hub.clock())
                    wait = max(1, min(self.poll_timeout, int(nxt - hub.clock()) + 1)) if self.poll_timeout else 0
                    if self.poll_once(timeout=wait) == 0 and time.monotonic() - t0 < 0.5:
                        self.sleep(0.5)  # an empty answer that came back at once: don't spin
                    backoff = 2.0
                except ChannelError as e:
                    self._error(str(e))
                    core._log("approval_poll_failed", error=str(e))
                    self.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
        finally:
            self.polling = False

    # -- answers
    def handle_update(self, u: dict) -> str:
        """→ what happened: ignored / unknown / already_decided / approved / denied / failed."""
        cq = u.get("callback_query") if isinstance(u, dict) else None
        if not isinstance(cq, dict):
            return "ignored"
        msg = cq.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        from_id = (cq.get("from") or {}).get("id")
        if chat_id != self.cfg["chat_id"] or from_id != self.cfg["user_id"]:
            core._log("approval_callback_ignored", reason="other chat or user")
            return "ignored"  # no answer at all to strangers
        parsed = parse_callback(cq.get("data"))
        cid = str(cq.get("id") or "")
        if parsed is None:
            self._answer(cid, "Unknown or expired request.")
            return "unknown"
        action, nonce = parsed
        rec = core.find_pending_by_nonce(self.hub.root, nonce)
        if rec is None or rec.get("message_id") != msg.get("message_id"):
            self._answer(cid, "This request is no longer open (already decided or expired).")
            return "already_decided" if rec is None else "unknown"
        out, final = self.hub.decide(rec["request_id"], action, self.via)
        res = (final or {}).get("result") or {}
        self._answer(cid, {"approved": f"Approved. {core.clean(res.get('note') or '', 150)}".strip(),
                           "denied": "Denied. Nothing was done.",
                           "failed": f"Approved, but not done: {core.clean(res.get('reason') or '', 150)}"}.get(
            out, "This request is no longer open (already decided or expired)."))
        return out

    def _answer(self, cid: str, text: str) -> None:
        if not cid:
            return
        try:
            self.api.answer(cid, text)
        except ChannelError as e:
            core._log("approval_answer_failed", error=str(e))
