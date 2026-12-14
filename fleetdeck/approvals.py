"""Out-of-band owner approval through a dedicated Telegram bot (docs/oob-approval.md).

A tool that needs the owner's approval (grant_action, close_cli_window(force=true)) creates a *request*; the server
sends the owner an Approve/Deny message and reads the answer itself by long-polling getUpdates — no inbound port, and
no model on the path. Only when the owner presses Approve does the server act (write the grant, close the window).

Standard library only. Secrets (bot token, chat id) are read from a 0600 file or the environment, kept in memory, and
never written to results, logs or exception texts: every Bot API call goes through `TelegramAPI.call`, which reports
failures as `ChannelError("http 409")` / `ChannelError("URLError")` and nothing more.

Request states (§3.2): pending → approved → used, pending → denied, pending → expired, approved → expired.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Callable

PENDING, APPROVED, DENIED, EXPIRED, USED = "pending", "approved", "denied", "expired", "used"
TERMINAL = (DENIED, EXPIRED, USED)
KINDS = ("grant", "close_window")

PENDING_TTL = 120          # Q5: a request expires after 120 s without an answer
WAIT_DEFAULT = 45          # Q5: the tool waits up to 45 s for the answer
MAX_PENDING_TOTAL = 3      # §3.3
DENY_COOLDOWN = 120        # §3.3: same window + kind can't be asked again for 2 minutes after a Deny
KEEP_TERMINAL = 24 * 3600  # terminal records are deleted after a day
POLL_TIMEOUT = 25          # getUpdates long-poll seconds
CALLBACK_PREFIX = "fd1"

_RID_RE = re.compile(r"^[0-9a-f]{32}$")
_TOKEN_RE = re.compile(r"^\d{3,20}:[A-Za-z0-9_-]{20,100}$")
_CB_RE = re.compile(r"^fd1:([ad]):([A-Za-z0-9_-]{16,43})$")
_CODE_ALPHABET = "ACDEFHJKLMNPQRTUVWXY34679"  # no look-alikes (0/O, 1/I/L, 2/Z, 5/S, 8/B)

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
class ChannelError(Exception):
    """A Bot API call failed. The message is only a kind ("http 409", "URLError", "api error") — never a URL or token."""


class TelegramAPI:
    BASE = "https://api.telegram.org"

    def __init__(self, token: str, opener: Callable = urllib.request.urlopen):
        self._token, self._open = token, opener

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

    def chat_type(self, chat_id: int) -> str | None:
        res = self.call("getChat", {"chat_id": chat_id})
        return res.get("type") if isinstance(res, dict) else None


# ── request store: <root>/approvals/<request_id>.json (0600, atomic) ────────────────────────────────────────────
_lock = threading.RLock()


def approvals_dir(root) -> Path:
    return Path(root) / "approvals"


def _ensure(root) -> Path:
    d = approvals_dir(root)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(d, 0o700)
    return d


class _Locked:
    """Thread lock + an flock on approvals/.lock, so several fleetdeck servers sharing a state folder don't race."""

    def __init__(self, root):
        self.root = root

    def __enter__(self):
        _lock.acquire()
        try:
            d = _ensure(self.root)
            self.fd = os.open(d / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(self.fd, fcntl.LOCK_EX)
        except BaseException:
            _lock.release()
            raise
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
        finally:
            _lock.release()


def _write(root, rec: dict) -> None:
    d = _ensure(root)
    rid = rec["request_id"]
    if not _RID_RE.match(rid):
        raise ValueError("invalid request id")
    tmp = d / f"{rid}.json.{os.getpid()}.{threading.get_ident()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, json.dumps(rec, ensure_ascii=False).encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    os.rename(tmp, d / f"{rid}.json")


def load(root, rid: str) -> dict | None:
    if not isinstance(rid, str) or not _RID_RE.match(rid):
        return None
    try:
        r = json.loads((approvals_dir(root) / f"{rid}.json").read_text())
        return r if isinstance(r, dict) else None
    except (OSError, ValueError):
        return None


def all_requests(root) -> list[dict]:
    out = []
    try:
        files = sorted(approvals_dir(root).glob("*.json"))
    except OSError:
        return out
    for f in files:
        if (r := load(root, f.stem)) is not None:
            out.append(r)
    return sorted(out, key=lambda r: r.get("created_at", 0))


def nonce_digest(nonce: str) -> str:
    return hashlib.sha256(nonce.encode()).hexdigest()


def _match_code() -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(4))


def new_request(kind: str, window: dict, params: dict, lines: list[str], title: str,
                now: float | None = None, ttl: int = PENDING_TTL) -> tuple[dict, str]:
    """→ (record, nonce). The nonce goes only into the Telegram buttons; the record keeps its SHA-256."""
    if kind not in KINDS:
        raise ValueError(f"unknown approval kind {kind!r}")
    now = time.time() if now is None else now
    nonce = secrets.token_urlsafe(16)
    rec = {"v": 1, "request_id": uuid.uuid4().hex, "kind": kind, "params": params, "window": window,
           "title": title, "lines": lines, "match_code": _match_code(), "nonce_sha256": nonce_digest(nonce),
           "message_id": None, "status": PENDING, "created_at": now, "expires_at": now + ttl,
           "owner_pid": os.getpid(), "owner_start": _proc_start(os.getpid()),
           "decided_at": None, "decided_via": None, "result": None}
    return rec, nonce


def transition(root, rid: str, frm: tuple, to: str, now: float | None = None, **fields) -> dict | None:
    """Move a request from one of `frm` to `to` (one way, under the lock). → the new record, or None if it wasn't in
    one of `frm` (already decided, unknown)."""
    with _Locked(root):
        r = load(root, rid)
        if r is None or r.get("status") not in frm:
            return None
        r["status"] = to
        if to != PENDING and r.get("decided_at") is None:
            r["decided_at"] = time.time() if now is None else now
        r.update(fields)
        _write(root, r)
        return r


def update(root, rid: str, **fields) -> dict | None:
    with _Locked(root):
        r = load(root, rid)
        if r is None:
            return None
        r.update(fields)
        _write(root, r)
        return r


def find_pending_by_nonce(root, nonce: str) -> dict | None:
    h = nonce_digest(nonce)
    return next((r for r in all_requests(root) if r.get("status") == PENDING
                 and secrets.compare_digest(str(r.get("nonce_sha256", "")), h)), None)


def _proc_start(pid: int) -> str | None:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def _owner_alive(r: dict) -> bool:
    pid = r.get("owner_pid")
    return isinstance(pid, int) and _proc_start(pid) is not None and _proc_start(pid) == r.get("owner_start")


def expire_orphans(root, now: float | None = None) -> list[dict]:
    """Pending requests whose server process is gone (restart, crash) can't be acted on as asked → expired
    (decided_via "restart"). Requests of other live fleetdeck processes sharing the state folder are left alone.
    → the expired records."""
    out = []
    for r in all_requests(root):
        if r.get("status") == PENDING and not _owner_alive(r):
            if (done := transition(root, r["request_id"], (PENDING,), EXPIRED, now=now, decided_via="restart")):
                out.append(done)
    return out


def admission(root, sid: str, kind: str, now: float | None = None) -> tuple[str | None, list[dict]]:
    """Limits of §3.3 → (refusal or None, pending requests of the same window + kind that the new one replaces)."""
    now = time.time() if now is None else now
    reqs = all_requests(root)
    same = [r for r in reqs if (r.get("window") or {}).get("session_id") == sid and r.get("kind") == kind]
    denied = [r for r in same if r.get("status") == DENIED and now - float(r.get("decided_at") or 0) < DENY_COOLDOWN]
    if denied:
        left = int(DENY_COOLDOWN - (now - float(denied[-1]["decided_at"])))
        return (f"The owner denied this a moment ago; it can't be asked again for {left} s. "
                "Don't repeat the request — ask the owner in the conversation what they want.", [])
    replace = [r for r in same if r.get("status") == PENDING]
    others = [r for r in reqs if r.get("status") == PENDING and r not in replace]
    if len(others) >= MAX_PENDING_TOTAL:
        return (f"{len(others)} approval requests are already waiting for the owner; no more are sent until they are "
                "answered or expire.", [])
    return None, replace


def sweep(root, now: float | None = None) -> int:
    """Delete terminal records older than a day and stray temp files."""
    now = time.time() if now is None else now
    n = 0
    with _Locked(root):
        for r in all_requests(root):
            if r.get("status") in TERMINAL and now - float(r.get("decided_at") or r.get("created_at") or 0) > KEEP_TERMINAL:
                (approvals_dir(root) / f"{r['request_id']}.json").unlink(missing_ok=True)
                n += 1
        for f in approvals_dir(root).glob("*.tmp"):
            try:
                if now - f.stat().st_mtime > 60:
                    f.unlink()
            except OSError:
                pass
    return n


# ── messages ─────────────────────────────────────────────────────────────────────────────────────────────────────
def clean(text, n: int = 60) -> str:
    t = "".join(ch if ch.isprintable() else " " for ch in str(text or ""))
    t = " ".join(t.split())
    return t if len(t) <= n else t[: n - 1] + "…"


def _hhmm(t: float) -> str:
    return time.strftime("%H:%M", time.localtime(t))


def render(rec: dict) -> str:
    """Plain text (no parse mode, so names can't add formatting or links)."""
    head = f"fleetdeck approval  {rec['match_code']}\n{clean(rec.get('title'), 120)}"
    body = "\n".join(clean(ln, 120) for ln in rec.get("lines") or [])
    return f"{head}\n{body}\nApprove by {_hhmm(rec['expires_at'])}"


def keyboard(nonce: str) -> list:
    return [[{"text": "Approve", "callback_data": f"{CALLBACK_PREFIX}:a:{nonce}"},
             {"text": "Deny", "callback_data": f"{CALLBACK_PREFIX}:d:{nonce}"}]]


def final_text(rec: dict) -> str:
    st, res = rec.get("status"), rec.get("result") or {}
    if st in (APPROVED, USED):
        tail = f"✔ approved {_hhmm(rec.get('decided_at') or time.time())}"
        if res.get("note"):
            tail += f" — {clean(res['note'], 100)}"
    elif st == DENIED:
        tail = f"✖ denied {_hhmm(rec.get('decided_at') or time.time())}"
    else:
        tail = {"timeout": "expired (no answer)", "restart": "expired (server restarted)",
                "channel_error": "expired (channel error)", "replaced": "replaced by a newer request",
                "window_closed": "expired (window closed)", "not_done": "not done"}.get(rec.get("decided_via"), "expired")
        if res.get("reason"):
            tail += f": {clean(res['reason'], 100)}"
    return f"fleetdeck approval  {rec['match_code']}\n{clean(rec.get('title'), 120)}\n" + \
        "\n".join(clean(ln, 120) for ln in rec.get("lines") or []) + f"\n{tail}"


def parse_callback(data) -> tuple[str, str] | None:
    """'fd1:a:<nonce>' → ("approve", nonce); 'fd1:d:<nonce>' → ("deny", nonce); anything else → None."""
    m = _CB_RE.match(data) if isinstance(data, str) else None
    if not m:
        return None
    return ("approve" if m.group(1) == "a" else "deny"), m.group(2)


# ── the service: sends requests, polls for answers, runs the action on Approve ──────────────────────────────────
Handler = Callable[[dict], dict]  # record → {"ok": bool, "note"/"reason": str, ...}; runs the approved action


def _log(event: str, **kw) -> None:
    print(f"[fleetdeck] {event} {json.dumps(kw, default=str)[:400]}", file=sys.stderr, flush=True)


class ApprovalService:
    """One per server process. `handlers[kind](record)` performs the approved action; it must work from the record
    alone (any fleetdeck process sharing the state folder may receive the owner's answer)."""

    def __init__(self, root, cfg: dict, api=None, handlers: dict | None = None, poll_timeout: int = POLL_TIMEOUT,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep):
        self.root, self.cfg = Path(root), cfg
        self.api = api or TelegramAPI(cfg["token"])
        self.handlers = handlers or {}
        self.poll_timeout, self.clock, self.sleep = poll_timeout, clock, sleep
        self._cond = threading.Condition()
        self._thread: threading.Thread | None = None
        self._chat_checked = False
        self.last_poll_ok: float | None = None
        self.last_error: str | None = None
        self.last_error_at: float | None = None
        self.polling = False
        self._stop = threading.Event()

    def stop(self) -> None:
        """End the poller (tests; the server just exits)."""
        self._stop.set()
        self._notify_waiters()

    # -- helpers
    def _offset_file(self) -> Path:
        return approvals_dir(self.root) / "offset"

    def _offset(self) -> int | None:
        try:
            return int(self._offset_file().read_text().strip())
        except (OSError, ValueError):
            return None

    def _set_offset(self, n: int) -> None:
        d = _ensure(self.root)
        tmp = d / f"offset.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, str(n).encode())
        finally:
            os.close(fd)
        os.rename(tmp, self._offset_file())

    def _notify_waiters(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def _edit_final(self, rec: dict) -> None:
        if rec.get("message_id"):
            try:
                self.api.edit(self.cfg["chat_id"], int(rec["message_id"]), final_text(rec))
            except ChannelError as e:
                _log("approval_edit_failed", request_id=rec["request_id"], error=str(e))

    def _error(self, kind: str) -> None:
        self.last_error, self.last_error_at = kind, self.clock()

    # -- requests
    def expire_orphans(self) -> int:
        """Server start: see expire_orphans(); the phone messages are edited too."""
        done = expire_orphans(self.root, self.clock())
        for r in done:
            self._edit_final(r)
        return len(done)

    def create(self, kind: str, window: dict, params: dict, title: str, lines: list[str]) -> dict:
        """Send a new request. → the record (status pending, or expired with decided_via channel_error), or raises
        ValueError with the refusal of §3.3."""
        sweep(self.root, self.clock())
        why, replace = admission(self.root, window["session_id"], kind, self.clock())
        if why:
            raise ValueError(why)
        for old in replace:
            if (done := transition(self.root, old["request_id"], (PENDING,), EXPIRED, now=self.clock(),
                                   decided_via="replaced")):
                self._edit_final(done)
        rec, nonce = new_request(kind, window, params, lines, title, now=self.clock())
        with _Locked(self.root):
            _write(self.root, rec)
        try:
            if not self._chat_checked:
                if self.api.chat_type(self.cfg["chat_id"]) != "private":
                    raise ChannelError("not a private chat")
                self._chat_checked = True
            mid = self.api.send(self.cfg["chat_id"], render(rec), keyboard(nonce))
        except ChannelError as e:
            self._error(str(e))
            _log("approval_send_failed", request_id=rec["request_id"], error=str(e))
            return transition(self.root, rec["request_id"], (PENDING,), EXPIRED, now=self.clock(),
                              decided_via="channel_error", result={"reason": f"sending failed ({e})"}) or rec
        rec = update(self.root, rec["request_id"], message_id=mid) or rec
        _log("approval_requested", request_id=rec["request_id"], kind=kind, match_code=rec["match_code"])
        self.ensure_polling()
        return rec

    def wait(self, rid: str, seconds: float) -> dict | None:
        """Wait until the request leaves pending (or `seconds` pass). → the current record."""
        deadline = self.clock() + max(0.0, seconds)
        while True:
            r = load(self.root, rid)
            if r is None or r.get("status") != PENDING:
                return r
            left = deadline - self.clock()
            if left <= 0:
                return r
            with self._cond:
                self._cond.wait(min(left, 1.0))

    # -- polling (option B: only while a request is pending)
    def ensure_polling(self) -> None:
        with self._cond:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._poll_loop, daemon=True, name="fleetdeck-approvals")
            self._thread.start()

    def _pending(self) -> list[dict]:
        return [r for r in all_requests(self.root) if r.get("status") == PENDING]

    def expire_due(self) -> int:
        n, now = 0, self.clock()
        for r in self._pending():
            if float(r.get("expires_at", 0)) <= now:
                failing = self.last_error_at is not None and self.last_error_at >= float(r.get("created_at", 0)) and \
                    (self.last_poll_ok is None or self.last_poll_ok < self.last_error_at)
                if (done := transition(self.root, r["request_id"], (PENDING,), EXPIRED, now=now,
                                       decided_via="channel_error" if failing else "timeout")):
                    n += 1
                    self._edit_final(done)
        if n:
            self._notify_waiters()
        return n

    def poll_once(self, timeout: int | None = None) -> int:
        """One getUpdates round. → number of updates handled. Raises ChannelError."""
        ups = self.api.updates(self._offset(), self.poll_timeout if timeout is None else timeout)
        self.last_poll_ok = self.clock()
        n = 0
        for u in ups:
            uid = u.get("update_id") if isinstance(u, dict) else None
            if isinstance(uid, int):
                self._set_offset(uid + 1)  # acknowledged at the next getUpdates, even if handling fails
            try:
                self.handle_update(u)
            except Exception as e:  # noqa: BLE001 — one bad update must not stop the poller
                _log("approval_update_error", error=type(e).__name__)
            n += 1
        return n

    def _poll_loop(self) -> None:
        self.polling = True
        backoff = 2.0
        try:
            while not self._stop.is_set():
                self.expire_due()
                if not self._pending():
                    try:
                        self.poll_once(timeout=0)  # acknowledge what was handled; answer late presses with "expired"
                    except ChannelError:
                        pass
                    if not self._pending():
                        return
                try:
                    t0 = time.monotonic()
                    nxt = min((float(r.get("expires_at", 0)) for r in self._pending()), default=self.clock())
                    wait = max(1, min(self.poll_timeout, int(nxt - self.clock()) + 1)) if self.poll_timeout else 0
                    if self.poll_once(timeout=wait) == 0 and time.monotonic() - t0 < 0.5:
                        self.sleep(0.5)  # an empty answer that came back at once: don't spin
                    backoff = 2.0
                except ChannelError as e:
                    self._error(str(e))
                    _log("approval_poll_failed", error=str(e))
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
            _log("approval_callback_ignored", reason="other chat or user")
            return "ignored"  # no answer at all to strangers
        parsed = parse_callback(cq.get("data"))
        cid = str(cq.get("id") or "")
        if parsed is None:
            self._answer(cid, "Unknown or expired request.")
            return "unknown"
        action, nonce = parsed
        rec = find_pending_by_nonce(self.root, nonce)
        if rec is None or rec.get("message_id") != msg.get("message_id"):
            self._answer(cid, "This request is no longer open (already decided or expired).")
            return "already_decided" if rec is None else "unknown"
        if float(rec.get("expires_at", 0)) <= self.clock():
            self.expire_due()
            self._answer(cid, "Expired — nothing was done.")
            return "already_decided"
        rid = rec["request_id"]
        if action == "deny":
            done = transition(self.root, rid, (PENDING,), DENIED, now=self.clock(), decided_via="telegram")
            if done is None:
                self._answer(cid, "Already decided.")
                return "already_decided"
            self._answer(cid, "Denied. Nothing was done.")
            self._edit_final(done)
            _log("approval_decided", request_id=rid, status=DENIED)
            self._notify_waiters()
            return "denied"
        done = transition(self.root, rid, (PENDING,), APPROVED, now=self.clock(), decided_via="telegram")
        if done is None:  # a double tap or another process won
            self._answer(cid, "Already decided.")
            return "already_decided"
        handler = self.handlers.get(done["kind"])
        try:
            res = handler(done) if handler else {"ok": False, "reason": "this server can't perform that action"}
        except Exception as e:  # noqa: BLE001
            res = {"ok": False, "reason": f"failed ({type(e).__name__})"}
        if res.get("ok"):
            final = update(self.root, rid, status=res.get("status", APPROVED), result=res) or done
            self._answer(cid, f"Approved. {clean(res.get('note') or '', 150)}".strip())
            out = "approved"
        else:
            final = update(self.root, rid, status=EXPIRED, decided_via="not_done", result=res) or done
            self._answer(cid, f"Approved, but not done: {clean(res.get('reason') or '', 150)}")
            out = "failed"
        self._edit_final(final)
        _log("approval_decided", request_id=rid, status=final.get("status"))
        self._notify_waiters()
        return out

    def _answer(self, cid: str, text: str) -> None:
        if not cid:
            return
        try:
            self.api.answer(cid, text)
        except ChannelError as e:
            _log("approval_answer_failed", error=str(e))

    def status(self) -> dict:
        def iso(t):
            return None if t is None else time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))
        return {"poller": "polling" if self.polling else "idle", "last_poll_ok": iso(self.last_poll_ok),
                "last_error": self.last_error, "last_error_at": iso(self.last_error_at),
                "pending": len(self._pending())}


# ── process-wide instance ────────────────────────────────────────────────────────────────────────────────────────
_service: ApprovalService | None = None
_service_key: tuple | None = None
_started_roots: set = set()


def service(root, handlers: dict, env=os.environ) -> tuple[ApprovalService | None, dict]:
    """The configured service for this process (re-read config on every call; a changed token makes a new one).
    → (service or None, config report)."""
    global _service, _service_key
    cfg, report = load_config(env)
    with _lock:
        if cfg is None:
            return None, report
        key = (str(root), cfg["token"], cfg["chat_id"], cfg["user_id"])
        if _service is None or _service_key != key:
            _service, _service_key = ApprovalService(root, cfg, handlers=handlers), key
        _service.handlers = handlers
        svc = _service
    if str(root) not in _started_roots:
        _started_roots.add(str(root))
        threading.Thread(target=_startup_cleanup, args=(svc,), daemon=True, name="fleetdeck-approvals-start").start()
    return svc, report


def _startup_cleanup(svc: ApprovalService) -> None:
    try:
        svc.expire_orphans()
    except Exception as e:  # noqa: BLE001
        _log("approval_startup_error", error=type(e).__name__)


def reset_for_tests() -> None:
    global _service, _service_key
    with _lock:
        _service, _service_key = None, None
        _started_roots.clear()
