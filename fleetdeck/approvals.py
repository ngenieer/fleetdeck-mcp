"""Out-of-band owner approval (docs/oob-approval.md): the desktop dialog and a dedicated Telegram bot, asked at once.

A tool that needs the owner's approval (grant_action, close_cli_window(force=true)) creates a *request*. The server
shows a dialog on this computer's screen (unless it is locked) and sends the owner an Approve/Deny message, reading the
answer itself by long-polling getUpdates — no inbound port, and no model on either path. The first answer counts; the
other channel is tidied up. Only on Approve does the server act (write the grant, close the window).

This module is the channel-independent core: the request store, limits, the shared message text, and the service
with its one decision path. The channels (fleetdeck/approval_channels/: Telegram, the desktop dialog) and the place
they are registered live in that package. Standard library only.

Request states (§3.2): pending → approved → used, pending → denied, pending → expired, approved → expired.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import sys
import threading
import time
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

_RID_RE = re.compile(r"^[0-9a-f]{32}$")
_CODE_ALPHABET = "ACDEFHJKLMNPQRTUVWXY34679"  # no look-alikes (0/O, 1/I/L, 2/Z, 5/S, 8/B)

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


def final_text(rec: dict) -> str:
    st, res = rec.get("status"), rec.get("result") or {}
    where = rec.get("decided_where") or _channels.where(rec.get("decided_via"))
    where = f" {where}" if where else ""
    if st in (APPROVED, USED):
        tail = f"✔ approved{where} {_hhmm(rec.get('decided_at') or time.time())}"
        if res.get("note"):
            tail += f" — {clean(res['note'], 100)}"
    elif st == DENIED:
        tail = f"✖ denied{where} {_hhmm(rec.get('decided_at') or time.time())}"
    else:
        tail = {"timeout": "expired (no answer)", "restart": "expired (server restarted)",
                "channel_error": "expired (channel error)", "replaced": "replaced by a newer request",
                "window_closed": "expired (window closed)", "not_done": "not done"}.get(rec.get("decided_via"), "expired")
        if res.get("reason"):
            tail += f": {clean(res['reason'], 100)}"
    return f"fleetdeck approval  {rec['match_code']}\n{clean(rec.get('title'), 120)}\n" + \
        "\n".join(clean(ln, 120) for ln in rec.get("lines") or []) + f"\n{tail}"


# ── audit record (fleetdeck/audit.py): requests and their outcomes, no secret values ───────────────────────────────
def audit_action(rec: dict) -> str:
    """What was asked: git_push / git_merge for a grant, close_window_force for close_cli_window(force=true)."""
    if rec.get("kind") == "close_window":
        return "close_window_force"
    return str((rec.get("params") or {}).get("action") or "git_push")


def audit_channel(via) -> str | None:
    """The channel name (phone, desktop, …) for a record's decided_via, or None when no channel decided it."""
    return next((c.name for c in _channels.REGISTRY if c.via == via), None)


def _audit_base(rec: dict) -> dict:
    w = rec.get("window") or {}
    return {"request_id": rec.get("request_id"), "kind": rec.get("kind"), "action": audit_action(rec),
            "window": audit.window_fields(w), "sender": w.get("requester"),
            "target": audit.target_fields(rec.get("params"))}


def audit_requested(root, rec: dict) -> None:
    audit.append(root, {"event": "requested", **_audit_base(rec), "channels": rec.get("reached") or []})


def audit_outcome(rec: dict) -> tuple[str, str | None]:
    """→ (outcome, reason): approved | denied | timeout | approved_not_done | expired (+ why: restart, replaced, …)."""
    st, via = rec.get("status"), rec.get("decided_via")
    if st in (APPROVED, USED):
        return "approved", None
    if st == DENIED:
        return "denied", None
    if via == "timeout":
        return "timeout", None
    if via == "not_done":
        return "approved_not_done", str((rec.get("result") or {}).get("reason") or "") or None
    return "expired", via


def audit_decided(root, rec: dict) -> None:
    outcome, reason = audit_outcome(rec)
    audit.append(root, {"event": "decided", **_audit_base(rec), "outcome": outcome, "reason": reason,
                        "channel": audit_channel(rec.get("decided_via")) or audit_channel(rec.get("approved_via")),
                        "grant_id": (rec.get("result") or {}).get("grant_id")})


# ── the service: asks on every channel at once, takes the first answer, runs the action on Approve ─────────────
Handler = Callable[[dict], dict]  # record → {"ok": bool, "note"/"reason": str, ...}; runs the approved action


def _log(event: str, **kw) -> None:
    print(f"[fleetdeck] {event} {json.dumps(kw, default=str)[:400]}", file=sys.stderr, flush=True)


class ApprovalService:
    """One per server process. Knows only a list of channels (approval_channels.base.ApprovalChannel); every answer
    comes back through `decide`. `handlers[kind](record)` performs the approved action; it must work from the record
    alone (any fleetdeck process sharing the state folder may receive the owner's answer).

    `channels` is the list to use. Without it, the channels are built by the registry from what is given here —
    `cfg`/`api` for the phone, `desktop` (a DesktopChannel or a dialog backend), and tuning values — the form older
    callers and the tests use."""

    def __init__(self, root, cfg: dict | None = None, api=None, handlers: dict | None = None,
                 poll_timeout: int | None = None, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, desktop=None, dialog_poll: float | None = None,
                 channels: list | None = None):
        self.root = Path(root)
        self.handlers = handlers or {}
        self.clock, self.sleep = clock, sleep
        self._cond = threading.Condition()
        self._stop = threading.Event()
        if channels is None:
            tuning = {"sleep": sleep, **({"poll_timeout": poll_timeout} if poll_timeout is not None else {}),
                      **({"dialog_poll": dialog_poll} if dialog_poll is not None else {})}
            channels, _ = _channels.build(given={"phone": {"cfg": cfg, "api": api}, "desktop": desktop},
                                                  tuning=tuning)
        self.channels = list(channels)
        for ch in self.channels:
            ch.attach(self)

    def channel(self, name: str):
        return next((c for c in self.channels if c.name == name), None)

    def stop(self) -> None:
        """End the channels' threads and close what is open (tests; the server just exits)."""
        self._stop.set()
        for ch in self.channels:
            ch.stop()
        self._notify_waiters()

    def stopped(self) -> bool:
        return self._stop.is_set()

    # -- helpers
    def _notify_waiters(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def _finish(self, rec: dict) -> None:
        """A request left pending: every channel shows the outcome or closes what it opened; waiters wake up. The
        outcome goes to the audit record (fleetdeck/audit.py) — every path out of pending passes here once."""
        audit_decided(self.root, rec)
        for ch in self.channels:
            try:
                ch.finish(rec)
            except Exception as e:  # noqa: BLE001 — tidying up one channel must not stop the others
                _log("approval_finish_failed", channel=ch.name, error=type(e).__name__)
        self._notify_waiters()

    def pending(self) -> list[dict]:
        return [r for r in all_requests(self.root) if r.get("status") == PENDING]

    _pending = pending

    # -- requests
    def expire_orphans(self) -> int:
        """Server start: see expire_orphans(); the channels show the outcome (e.g. the phone message is edited)."""
        done = expire_orphans(self.root, self.clock())
        for r in done:
            self._finish(r)
        return len(done)

    def create(self, kind: str, window: dict, params: dict, title: str, lines: list[str]) -> dict:
        """Ask on every channel at once. → the record (status pending, or expired with decided_via channel_error when
        no channel was reached), or raises ValueError with the refusal of §3.3."""
        sweep(self.root, self.clock())
        why, replace = admission(self.root, window["session_id"], kind, self.clock())
        if why:
            raise ValueError(why)
        for old in replace:
            if (done := transition(self.root, old["request_id"], (PENDING,), EXPIRED, now=self.clock(),
                                   decided_via="replaced")):
                self._finish(done)
        rec, nonce = new_request(kind, window, params, lines, title, now=self.clock())
        with _Locked(self.root):
            _write(self.root, rec)
        asked, reached = {n: "off" for n in _channels.names()}, []
        for ch in sorted(self.channels, key=lambda c: getattr(c, "ask_priority", 0)):
            try:
                ok, what = ch.ask(load(self.root, rec["request_id"]) or rec, nonce)
            except Exception as e:  # noqa: BLE001 — a broken channel must not break the request
                ok, what = False, f"failed ({type(e).__name__})"
            asked[ch.name] = what
            if ok:
                reached.append(ch.name)
        rec = update(self.root, rec["request_id"], channels=asked, reached=reached) or rec
        audit_requested(self.root, rec)
        if not reached:
            detail = "; ".join(f"{n}: {w}" for n, w in asked.items())
            done = transition(self.root, rec["request_id"], (PENDING,), EXPIRED, now=self.clock(),
                              decided_via="channel_error", result={"reason": f"no approval channel reached ({detail})"})
            if done:
                audit_decided(self.root, done)
            return done or load(self.root, rec["request_id"]) or rec
        _log("approval_requested", request_id=rec["request_id"], kind=kind, match_code=rec["match_code"], channels=asked)
        return load(self.root, rec["request_id"]) or rec

    def wait(self, rid: str, seconds: float) -> dict | None:
        """Wait until the request is decided and, after an Approve, its action has finished (or `seconds` pass).
        → the current record."""
        deadline = self.clock() + max(0.0, seconds)
        while True:
            r = load(self.root, rid)
            if r is not None and r.get("status") == PENDING and float(r.get("expires_at", 0)) <= self.clock():
                self.expire_due()
                r = load(self.root, rid)
            in_progress = r is not None and r.get("status") == APPROVED and r.get("result") is None  # action running
            if r is None or (r.get("status") != PENDING and not in_progress):
                return r
            left = deadline - self.clock()
            if left <= 0:
                return r
            with self._cond:
                self._cond.wait(min(left, 1.0))

    # -- one decision, whichever channel answers first
    def decide(self, rid: str, action: str, via: str) -> tuple[str, dict | None]:
        """Apply the owner's answer. Exactly one answer wins (one-way transition under the lock); every channel is
        then tidied up. → (approved | denied | failed | already_decided, record)."""
        rec = load(self.root, rid)
        if rec is None or rec.get("status") != PENDING:
            return "already_decided", rec
        if float(rec.get("expires_at", 0)) <= self.clock():
            self.expire_due()
            return "already_decided", load(self.root, rid)
        where = next((c.where for c in self.channels if c.via == via), None)  # for the outcome text
        extra = {"decided_where": where} if where else {}
        if action == "deny":
            done = transition(self.root, rid, (PENDING,), DENIED, now=self.clock(), decided_via=via, **extra)
            if done is None:
                return "already_decided", load(self.root, rid)
            _log("approval_decided", request_id=rid, status=DENIED, via=via)
            self._finish(done)
            return "denied", done
        done = transition(self.root, rid, (PENDING,), APPROVED, now=self.clock(), decided_via=via, **extra)
        if done is None:  # another channel, a double tap, or another process won
            return "already_decided", load(self.root, rid)
        for ch in self.channels:  # before the action: a dialog must not linger while a window is being closed
            ch.withdraw(rid)
        handler = self.handlers.get(done["kind"])
        try:
            res = handler(done) if handler else {"ok": False, "reason": "this server can't perform that action"}
        except Exception as e:  # noqa: BLE001
            res = {"ok": False, "reason": f"failed ({type(e).__name__})"}
        if res.get("ok"):
            final, out = update(self.root, rid, status=res.get("status", APPROVED), result=res) or done, "approved"
        else:
            final, out = update(self.root, rid, status=EXPIRED, decided_via="not_done", approved_via=via,
                                result=res) or done, "failed"
        _log("approval_decided", request_id=rid, status=final.get("status"), via=via)
        self._finish(final)
        return out, final

    def channel_lost(self, rid: str, name: str, reason: str) -> None:
        """A channel can no longer answer `rid`: the request expires if no other channel reached it."""
        r = load(self.root, rid)
        if r is None or r.get("status") != PENDING:
            return
        if not [n for n in r.get("reached") or [] if n != name]:
            done = transition(self.root, rid, (PENDING,), EXPIRED, now=self.clock(), decided_via="channel_error",
                              result={"reason": reason})
            if done:
                self._finish(done)

    def expire_due(self) -> int:
        n, now = 0, self.clock()
        for r in self.pending():
            if float(r.get("expires_at", 0)) <= now:
                failing = any(ch.failing_since(float(r.get("created_at", 0))) for ch in self.channels)
                if (done := transition(self.root, r["request_id"], (PENDING,), EXPIRED, now=now,
                                       decided_via="channel_error" if failing else "timeout")):
                    n += 1
                    self._finish(done)
        return n

    def status(self) -> dict:
        """{"pending": n, "channels": {name: status}}; channel runtime fields (poller, last_error, …) also at the top
        level, as before the channels were split out."""
        chans = {ch.name: ch.status() for ch in self.channels}
        out = {"pending": len(self.pending())}
        for st in chans.values():
            for k, v in st.items():
                if k not in ("available", "reason"):
                    out.setdefault(k, v)
        return {**out, "channels": chans}

    # -- compatibility: older callers and the tests reach channel attributes on the service --------------------------
    @property
    def phone(self) -> bool:
        return self.channel("phone") is not None

    @property
    def desktop(self):
        ch = self.channel("desktop")
        return None if ch is None else ch.dialog

    @desktop.setter
    def desktop(self, dialog) -> None:
        self.channels = [c for c in self.channels if c.name != "desktop"]
        new, _ = _channels.build(given={"phone": None, "desktop": dialog})
        for ch in new:
            ch.attach(self)
        self.channels = sorted(self.channels + new, key=lambda c: _channels.names().index(c.name))

    @property
    def polling(self) -> bool:
        return any(getattr(c, "polling", False) for c in self.channels)

    def handle_update(self, u: dict) -> str:
        ch = self.channel("phone")
        return ch.handle_update(u) if ch is not None else "ignored"

    def __getattr__(self, name: str):  # only for names the service doesn't have: a channel's (poll_once, polling, …)
        for ch in self.__dict__.get("channels", ()):
            if hasattr(ch, name):
                return getattr(ch, name)
        raise AttributeError(name)

    def __setattr__(self, name: str, value) -> None:
        chans = self.__dict__.get("channels")
        if chans and name not in self.__dict__ and not hasattr(type(self), name):
            for ch in chans:
                if hasattr(ch, name):
                    setattr(ch, name, value)
                    return
        object.__setattr__(self, name, value)


# ── process-wide instance ────────────────────────────────────────────────────────────────────────────────────────
_service: ApprovalService | None = None
_service_key: tuple | None = None
_started_roots: set = set()


def service(root, handlers: dict, desktop=None, env=os.environ) -> tuple[ApprovalService | None, dict]:
    """The service for this process, with every registered channel that is set up and available now (the desktop
    channel needs `desktop`, built by the server with its session environment). Re-checked on every call (a changed
    setting makes a new service). → (service or None when no channel is available,
    {"configured": any channel available, "channels": {name: report}})."""
    global _service, _service_key
    chans, reports = _channels.build(env, given={"desktop": desktop} if desktop is not None else {})
    chans = [c for c in chans if c.status()["available"]]
    report = {"configured": bool(chans), "channels": reports}
    with _lock:
        if not chans:
            return None, report
        key = (str(root), tuple((c.name, _channel_key(c)) for c in chans))
        if _service is None or _service_key != key:
            _service, _service_key = ApprovalService(root, handlers=handlers, channels=chans), key
        _service.handlers = handlers
        svc = _service
    if str(root) not in _started_roots:
        _started_roots.add(str(root))
        threading.Thread(target=_startup_cleanup, args=(svc,), daemon=True, name="fleetdeck-approvals-start").start()
    return svc, report


def _channel_key(ch) -> object:
    """What identifies a channel's settings (a new bot token makes a new service). Never logged or returned."""
    cfg = getattr(ch, "cfg", None)
    return tuple(sorted(cfg.items())) if isinstance(cfg, dict) else id(getattr(ch, "dialog", ch))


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
    _channels.telegram.reset_webhook_state()


# ── the channel package (bound once, at import: each test file loads its own copy of the modules), and the names
#    that moved there, kept importable from here ──────────────────────────────────────────────────────────────────
from fleetdeck import approval_channels as _channels  # noqa: E402
from fleetdeck import audit  # noqa: E402
from fleetdeck.approval_channels.base import ChannelError  # noqa: E402
from fleetdeck.approval_channels.desktop import ENV_DESKTOP, DesktopChannel, DialogProgram, ZenityDialog  # noqa: E402
from fleetdeck.approval_channels.telegram import (  # noqa: E402
    CALLBACK_PREFIX,
    ENV_CHAT,
    ENV_FILE,
    ENV_TOKEN,
    ENV_USER,
    POLL_TIMEOUT,
    TelegramAPI,
    TelegramChannel,
    default_config_path,
    keyboard,
    load_config,
    parse_callback,
)

__all__ = ["CALLBACK_PREFIX", "ENV_CHAT", "ENV_DESKTOP", "ENV_FILE", "ENV_TOKEN", "ENV_USER", "POLL_TIMEOUT",
           "ApprovalService", "ChannelError", "DesktopChannel", "DialogProgram", "TelegramAPI", "TelegramChannel", "ZenityDialog",
           "default_config_path", "keyboard", "load_config", "parse_callback", "service"]
