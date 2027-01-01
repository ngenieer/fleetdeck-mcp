"""Completion relay, this computer's side (docs/completion-relay.md): tells the user's own relay when work handed over
through fleetdeck finishes or stops for the user, so that a claude.ai chat waiting there can go on by itself.

Off unless FLEETDECK_RELAY_URL is set. Independent of the completion notifications (notify.py): own watches, own limits.

- Leaves this computer: a random watch id, a state, a sequence number and durations. Never the instruction, the answer,
  a path, or a window, session or machine name.
- Everything that uses the network happens in one background thread. Tool calls only put a watch in the list, so a relay
  that is slow or down can't slow down or fail a send or a read.
- Each watch is a file in <state>/relay/watches/, so another server process goes on with it after a restart."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from urllib.parse import urlsplit

from . import setting_names, state
from .agents import base, registry
from .approval_channels import telegram

ENV_URL, ENV_KEY_FILE, ENV_TIMEOUT = "FLEETDECK_RELAY_URL", "FLEETDECK_RELAY_KEY_FILE", "FLEETDECK_RELAY_TIMEOUT"
WATCH_ID = re.compile(r"w_[0-9a-f]{32}")

POLL_S = 5.0
HEARTBEAT_S = 300
LEASE_S = 900                      # without a heartbeat for this long, the relay reports the work as `lost`
DEFAULT_TIMEOUT_S = 6 * 3600
MAX_TIMEOUT_S = 6 * 86400          # the relay's own limit
NEEDS_USER_AFTER_S = 30            # a prompt answered at the computer sooner than this doesn't wake the chat
STARTUP_AFTER_S = 45               # as notify.STARTUP_NOTICE_AFTER_S
MAX_WATCHES = 100
ADOPT_EVERY_S = 60                 # how often to look for watches whose server process is gone
KEEP_FILES_S = 7 * 86400           # a finished watch stays readable with get_reply(watch_id) for this long
RETRY_S = (2, 5, 15, 30, 60)
REFUSED_RETRY_S = 300              # wrong key, clock or address: won't pass by itself, but may be fixed meanwhile
GIVE_UP_AFTER_END_S = 86400        # the relay deletes a watch a day after its end

STOPS = ("needs_user", "needs_user_startup")
FINALS = ("done", "failed", "cancelled", "interrupted", "prompt_refused", "window_closed", "timeout")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The relay never redirects. Following one would hand the signature to another host, whose answer could then pass
    for the relay's."""

    def redirect_request(self, *a, **k):
        return None  # the 3xx becomes an HTTPError


_http_open = urllib.request.build_opener(_NoRedirect).open  # replaced in tests


# ── settings ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _read_url(raw: str) -> tuple[str | None, str | None]:
    """→ (base URL, problem). The problem never quotes the value."""
    try:
        u = urlsplit(raw)
        local = u.hostname in ("127.0.0.1", "localhost", "::1")
        _ = u.port
    except ValueError:
        return None, "not a valid URL"
    if u.scheme != "https" and not (u.scheme == "http" and local):
        return None, "must start with https://"
    if not u.hostname or u.username or u.password or u.query or u.fragment:
        return None, "must be only the relay's address"
    if u.path.rstrip("/") not in ("", "/mcp"):  # /mcp: the connector's address was pasted
        return None, "must be only the relay's address, without a path"
    return f"{u.scheme}://{u.netloc}", None


def _read_key(path: Path) -> tuple[str | None, str | None]:
    """→ (signal key, problem) from a KEY=value file such as relay-secrets.env; its other lines are ignored."""
    if not path.exists():
        return None, "key file not found"
    if why := telegram._file_refusal(path):  # same rules as the approval bot's file: 0600, owned by the user
        return None, f"key file refused: {why}"
    try:
        lines = path.read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return None, "key file can't be read"
    key = next((ln.split("=", 1)[1].strip().strip("\"'") for ln in lines if ln.strip().startswith("SIGNAL_KEY=")), "")
    if len(key) < 32 or re.search(r"\s", key):
        return None, "SIGNAL_KEY is missing from the key file, or shorter than 32 characters"
    return key, None


def config(env=os.environ) -> tuple[dict | None, dict]:
    """→ (settings or None, report). The settings hold the URL and the key; the report never does."""
    try:
        timeout = max(60, min(MAX_TIMEOUT_S, int(env.get(ENV_TIMEOUT, DEFAULT_TIMEOUT_S))))
    except ValueError:
        timeout = DEFAULT_TIMEOUT_S
    raw = (env.get(ENV_URL) or "").strip()
    if not raw:
        return None, {"on": False, "problem": None, "timeout": timeout}
    url, problem = _read_url(raw)
    if problem:
        return None, {"on": False, "problem": f"{ENV_URL} {problem}", "timeout": timeout}
    try:
        path = Path(env.get(ENV_KEY_FILE) or Path.home() / ".config/fleetdeck/relay-secrets.env").expanduser()
        key, problem = _read_key(path)
    except (OSError, RuntimeError) as e:  # a folder we may not enter; "~name" of a user that doesn't exist
        key, problem = None, f"key file can't be reached ({type(e).__name__})"
    if problem:
        return None, {"on": False, "problem": problem, "timeout": timeout}
    return {"url": url, "key": key, "timeout": timeout}, {"on": True, "problem": None, "timeout": timeout}


# ── watches and their files ─────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Watch:
    watch_id: str
    kind: str                       # "window" | "task"
    target: str                     # session id | task id
    since: float
    ends_at: float
    body: str | None = None         # what the instruction looks like in the transcript, as in base.ReplyAnchor
    typed: str | None = None
    record: str | None = None       # the transcript record it was found in; fixed from then on
    seen_open: bool = False
    startup_told: bool = False
    state: str = "working"
    seq: int = 1                    # number of the newest signal …
    acked: int = 0                  # … and of the last one the relay has answered
    closed_at: float | None = None  # nothing more to send
    owner: dict = field(default_factory=dict)  # {"pid", "start"} of the server process that looks after it


@dataclass
class _Look:
    """What is known only while the process runs."""
    progress: base.ReplyProgress | None = None
    next_scan: float = 0.0
    missing: int = 0                # looks in a row in which the window wasn't there
    waiting_since: float | None = None
    stop_token: object = None
    stop_told: bool = False         # the chat knows about the present stop


_lock = threading.RLock()
_own: dict[str, tuple[Watch, _Look]] = {}
_thread: threading.Thread | None = None
_wake = threading.Event()
_health: dict = {"failures": 0, "next_try": 0.0, "last": None, "last_ok_at": None, "clock_offset_s": None}
_next_heartbeat = 0.0
_next_adopt = 0.0
_next_look = 0.0
_others_open = False  # another live server process has open watches


def _dir() -> Path:
    return state.STATE_DIR.parent / "relay" / "watches"


def _proc_start(pid: int) -> str | None:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def _me() -> dict:
    return {"pid": os.getpid(), "start": _proc_start(os.getpid())}


def _save(w: Watch) -> None:
    d = _dir()
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = d / f".{w.watch_id}.{os.getpid()}.tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:  # it holds the instruction
        json.dump(asdict(w), f, ensure_ascii=False)
    os.replace(tmp, d / f"{w.watch_id}.json")


def _load(path: Path) -> Watch | None:
    try:
        raw = json.loads(path.read_text())
        return Watch(**{f.name: raw[f.name] for f in fields(Watch) if f.name in raw})
    except (OSError, ValueError, TypeError):
        return None


def _try_save(w: Watch) -> None:
    try:
        _save(w)
    except OSError as e:  # the watch still works, it just won't survive a restart
        state._log("relay_save_error", error=type(e).__name__)


# ── for the tools ───────────────────────────────────────────────────────────────────────────────────────────────────
def start(kind: str, target: str, *, since: float, body: str | None = None, typed: str | None = None,
          notify: bool = True, altered: bool = False) -> Watch | str | None:
    """Watch one piece of work for the relay. None: the relay is off. A text: why it isn't watched. Never raises, and
    never waits for the network. altered: the message reached the window with a different text."""
    try:
        cfg, report = config()
        if cfg is None:
            if report["problem"]:
                state._log("relay_config", problem=report["problem"])
            return None
        if not notify:
            return None
        if altered:
            return "the message arrived with a changed text, so its answer can't be told apart for sure"
        now = time.time()
        w = Watch("w_" + secrets.token_hex(16), kind, target, since, now + cfg["timeout"], body=body, typed=typed,
                  seen_open=kind == "window" and typed is None, owner=_me())
        with _lock:
            if len(_own) >= MAX_WATCHES:
                return f"{MAX_WATCHES} pieces of work are already watched"
            _own[w.watch_id] = (w, _Look())
            _try_save(w)
        _ensure_thread()
        return w
    except Exception as e:  # noqa: BLE001 — the relay must never fail a tool call
        state._log("relay_start_error", error=type(e).__name__)
        return None


def chat_knows_stop(w: Watch) -> None:
    """The tool result already says that the window waits for the user: don't wake the chat for that stop."""
    with _lock:
        own = _own.get(w.watch_id)
        if own:
            own[1].stop_told = True
            own[0].startup_told = True


AFTER_WAKING = ("The chat may notice the end late, or only when the user next writes, so don't promise a time. If the work may "
                "take long and you have a tool that schedules a later message or check in this chat, also schedule one "
                "(for example in 20 minutes) that makes the read_with call.")


def result(w: Watch | str | None, *, finished: bool, needs_user: bool = False) -> dict:
    """The `relay` key of a tool result ({} when the relay is off or there is nothing to wait for)."""
    if w is None or finished:
        return {}
    if isinstance(w, str):
        return {"relay": {"status": "not_watched", "next_step": f"The relay doesn't watch this work: {w}. Check later "
                                                                "with get_reply or get_task."}}
    read = f'get_reply(watch_id="{w.watch_id}")' if w.kind == "window" else f'get_task(task_id="{w.target}")'
    with _lock:
        # since this watch began, or not to be tried again yet (an old failure may be over by now)
        down = not w.acked and _health["failures"] > 0 and (_health["last"]["at"] >= w.since or time.time() < _health["next_try"])
    if down:
        return {"relay": {"status": "unavailable", "watch_id": w.watch_id, "read_with": read,
                          "next_step": "Not finished, and the completion relay can't be reached now: don't wait on it. If you "
                                       "have a tool that schedules a later message or check in this chat, schedule one that "
                                       "makes the read_with call. Otherwise tell the user that this chat won't notice the end."}}
    first = "First tell the user that the window needs them. Then call" if needs_user else "Now call"
    return {"relay": {
        "status": "registered" if w.acked else "registering", "watch_id": w.watch_id, "after": 0, "read_with": read,
        "next_step": f"Not finished. {first} wait_for_completion(watch_id, after) on the completion relay connector, tell the "
                     f"user you will report when it finishes, and end your turn. Don't poll meanwhile. {AFTER_WAKING} If you "
                     "have no wait_for_completion tool, say that the relay connector is off in this chat; if it says that the "
                     "watch_id doesn't exist, try once more, then use read_with later."}}


def find(watch_id: str) -> Watch:
    """The watch get_reply(watch_id=…) asks for, also when it has ended or belongs to another server process."""
    if not WATCH_ID.fullmatch(watch_id or ""):
        raise ValueError("watch_id must be the relay.watch_id of a fleetdeck result, as it is")
    with _lock:
        own = _own.get(watch_id)
    w = own[0] if own else _load(_dir() / f"{watch_id}.json")
    if w is None:
        raise ValueError("Unknown watch_id: it is mistyped, or more than a week old. Use get_reply(cli_session_id=…)")
    return w


def anchor(w: Watch) -> base.ReplyAnchor:
    """Where to find the instruction of w. Until it has been found, records that belong to other watches are left out,
    finished ones and those of other server processes included (hence the files)."""
    skip: set[str] = set()
    if w.record is None:
        with _lock:
            others = [o for o, _ in _own.values()]
        with contextlib.suppress(OSError):
            others += [o for p in _dir().glob("w_*.json") if (o := _load(p))]
        skip = {o.record for o in others if o.record and o.target == w.target and o.watch_id != w.watch_id}
    return base.ReplyAnchor(body=w.body, typed=w.typed, since=w.since, exact=True, record=w.record, skip=tuple(skip))


def report() -> dict:
    """self_check's config.relay. Neither the URL nor the key."""
    cfg, out = config()
    if cfg is None and not out["problem"]:
        similar = [e["name"] for e in setting_names.unknown() if e["similar"] == ENV_URL]
        out["why_off"] = f"{ENV_URL} isn't set" + (f"; {', '.join(similar)} looks like a misspelling of it" if similar else "")
        return out
    with _lock:
        h = dict(_health)
        out["watches"] = len(_own)
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t)) if t else None  # noqa: E731
    out["last_send"] = {**h["last"], "at": iso(h["last"]["at"])} if h["last"] else None
    out["last_success_at"] = iso(h["last_ok_at"])
    out["failures_in_a_row"] = h["failures"]
    if h["clock_offset_s"] is not None:
        out["clock_offset_s"] = h["clock_offset_s"]  # relay minus this computer
    return out


# ── looking at the work ─────────────────────────────────────────────────────────────────────────────────────────────
def _look_task(w: Watch) -> str | None:
    st = registry.get().task_status(base.TaskHandle(w.target)).extra["status"]
    if st == "running":
        return None
    return st if st in ("done", "failed", "cancelled") else "failed"


def _scan(agent, w: Watch, rt: _Look, now: float) -> str | None:
    """Read the transcript, if it has grown. → how the answer ended, or None."""
    t0 = time.monotonic()
    p = rt.progress = agent.reply_progress(w.target, anchor(w), rt.progress)
    rt.next_scan = now + 10 * (time.monotonic() - t0)  # a huge transcript is re-read less often
    if p.record and w.record != p.record:
        w.record = p.record
        _try_save(w)
    if p.done:
        return {"turn_end": "done", "prompt_refused": "prompt_refused"}.get(p.ended_by, "interrupted")
    return None


def _look_window(w: Watch, rt: _Look, now: float) -> str | None:
    agent = registry.for_session(w.target)
    # Before the watch ends without an answer (timeout here, window_closed below), the transcript is read whatever
    # next_scan says: a final state can't be taken back.
    if (now >= rt.next_scan or now >= w.ends_at) and (end := _scan(agent, w, rt, now)):
        return end
    p = rt.progress or base.ReplyProgress(readable=False)

    win = agent.window(w.target)
    if win is not None:
        rt.missing = 0
        if not w.seen_open:
            w.seen_open = True
            _try_save(w)
    elif w.seen_open:
        rt.missing += 1
        # At the second look: the last answer may be written as the window closes.
        return (_scan(agent, w, rt, now) or "window_closed") if rt.missing >= 2 else None
    elif not w.startup_told and not p.readable and now - w.since >= STARTUP_AFTER_S:
        w.startup_told = True
        if agent.startup_prompt(w.target, state._opened_load().get(w.target)):
            return "needs_user_startup"

    # Also while the instruction isn't in the transcript yet: it then waits behind earlier work that needs the user.
    if win is not None and win.status == "waiting":
        if rt.waiting_since is None:
            rt.waiting_since, rt.stop_token = now, p.token
            rt.stop_told = rt.stop_told or w.state == "needs_user"  # told before a restart
        elif p.token != rt.stop_token:  # the transcript went on: answered, and stopped again between two looks
            rt.waiting_since, rt.stop_token, rt.stop_told = now, p.token, False
        if not rt.stop_told and now - rt.waiting_since >= NEEDS_USER_AFTER_S:
            rt.stop_told = True
            return "needs_user"
        return None
    rt.waiting_since, rt.stop_told = None, False
    if w.state in STOPS and (win is not None or p.readable):
        return "working"
    return None


def _look_at_all(now: float) -> None:
    with _lock:
        todo = [x for x in _own.values() if x[0].state not in FINALS]
    for w, rt in todo:
        try:
            new = _look_task(w) if w.kind == "task" else _look_window(w, rt, now)
        except Exception as e:  # noqa: BLE001 — one unreadable window must not stop the others
            state._log("relay_look_error", error=type(e).__name__)
            new = None
        if new is None and now >= w.ends_at:
            new = "timeout"
        if new:
            with _lock:
                w.state, w.seq = new, w.seq + 1
                _try_save(w)


# ── sending ─────────────────────────────────────────────────────────────────────────────────────────────────────────
class _SendError(Exception):
    def __init__(self, outcome: str, status: int | None = None):
        super().__init__(outcome)
        self.outcome, self.status = outcome, status


def sign(key: str, timestamp: str, path: str, body: bytes) -> str:
    text = "\n".join(("v1", timestamp, "POST", path, hashlib.sha256(body).hexdigest()))
    return "v1=" + hmac.new(key.encode(), text.encode(), hashlib.sha256).hexdigest()


def _post(path: str, data: dict) -> dict:
    """One signed request. Its errors carry a status or an exception name only: messages could hold the URL."""
    cfg, _ = config()
    if cfg is None:
        raise _SendError("not configured")
    body, timestamp = json.dumps(data).encode(), str(int(time.time()))
    req = urllib.request.Request(cfg["url"] + path, data=body, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": "fleetdeck-mcp",
        "X-Fleetdeck-Timestamp": timestamp, "X-Fleetdeck-Signature": sign(cfg["key"], timestamp, path, body)})
    try:
        with _http_open(req, timeout=10) as resp:
            out = json.loads(resp.read(1 << 20))
    except urllib.error.HTTPError as e:
        with contextlib.suppress(Exception):
            server_time = json.loads(e.read(4096)).get("server_time")
            if isinstance(server_time, int):
                _health["clock_offset_s"] = server_time - int(time.time())
        raise _SendError(f"http {e.code}", e.code) from None
    except Exception as e:  # noqa: BLE001
        raise _SendError(f"error {type(e).__name__}") from None
    # Anything else isn't the relay's answer (a proxy's or a sign-in page's, say), so nothing counts as delivered.
    if not isinstance(out, dict) or (type(out.get("seq")) is not int if path == "/v1/signal"
                                     else not isinstance(out.get("unknown"), list)):
        raise _SendError("error bad answer")
    return out


def _send(kind: str, path: str, data: dict) -> dict | None:
    """Send and keep the books. None: failed, and nothing is sent until _health["next_try"]."""
    try:
        out, outcome, status = _post(path, data), "ok", 200
    except _SendError as e:
        out, outcome, status = None, e.outcome, e.status
    now = time.time()
    with _lock:
        _health["last"] = {"what": kind, "outcome": outcome, "at": now}
        if out is not None:
            _health.update(failures=0, next_try=0.0, last_ok_at=now, clock_offset_s=None)
        elif status == 400:
            pass  # this one message is wrong, not the relay: the caller drops it
        else:
            _health["failures"] += 1
            refused = status is not None and 300 <= status < 500 and status != 429
            _health["next_try"] = now + (REFUSED_RETRY_S if refused
                                         else RETRY_S[min(_health["failures"], len(RETRY_S)) - 1])
    state._log("relay_send", what=kind, outcome=outcome)
    if status == 400:
        return {}
    return out


def _close(w: Watch, now: float) -> None:
    with _lock:
        w.closed_at = now
        _try_save(w)
        _own.pop(w.watch_id, None)


def _send_signals(now: float) -> None:
    with _lock:
        due = [w for w, _ in _own.values() if w.acked < w.seq]
    for w in due:
        if now > w.ends_at + GIVE_UP_AFTER_END_S:
            _close(w, now)
            continue
        if time.time() < _health["next_try"]:
            return
        seq, st = w.seq, w.state
        out = _send(st, "/v1/signal", {"watch_id": w.watch_id, "seq": seq, "state": st, "lease_s": LEASE_S,
                                       "max_s": max(1, min(MAX_TIMEOUT_S, int(w.ends_at - now)))})
        if out is None:
            return
        with _lock:
            stored = out.get("seq", 0)  # none when the relay refused this message (400)
            if (out and not out.get("accepted") and out.get("state") not in FINALS
                    and stored >= seq and (stored, out.get("state")) != (seq, st)):
                w.seq = stored + 1  # the relay knows a newer number than our file (e.g. restored from a backup): overtake it
                _try_save(w)
                continue
            w.acked = seq
            _try_save(w)
        if st in FINALS:
            _close(w, now)


def _heartbeat(now: float) -> None:
    global _next_heartbeat
    with _lock:
        ids = [w.watch_id for w, _ in _own.values() if w.acked and w.state not in FINALS]
    if not ids:
        _next_heartbeat = now + HEARTBEAT_S
        return
    if now < _next_heartbeat or now < _health["next_try"]:
        return
    out = _send("heartbeat", "/v1/heartbeat", {"watch_ids": ids, "lease_s": LEASE_S})
    if out is None:
        return
    _next_heartbeat = now + HEARTBEAT_S
    with _lock:
        for watch_id in out.get("unknown") or []:
            if watch_id in _own:  # the relay lost it: register it again, in its present state
                w = _own[watch_id][0]
                w.seq += 1
                _try_save(w)


# ── going on after a restart ────────────────────────────────────────────────────────────────────────────────────────
def _adopt(now: float) -> bool:
    """Take over open watches whose server process is gone, and delete old files. → whether another live process still
    has open ones (it may be the old server, about to end)."""
    d = _dir()
    if not d.is_dir():
        return False
    others = False
    with open(os.open(d / ".lock", os.O_RDWR | os.O_CREAT, 0o600), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for path in d.glob("w_*.json"):
            w = _load(path)
            if w is None or w.watch_id != path.stem or w.watch_id in _own:
                continue
            if w.closed_at is not None or now > w.ends_at + GIVE_UP_AFTER_END_S:
                if now - (w.closed_at or w.ends_at) > KEEP_FILES_S:
                    path.unlink(missing_ok=True)
                continue
            pid, began = w.owner.get("pid"), w.owner.get("start")
            if isinstance(pid, int) and began is not None and _proc_start(pid) == began:
                others = True
                continue
            w.owner = _me()
            # Its lease may be over: a signal renews it, and registers the watch again if the relay has dropped it.
            if w.acked >= w.seq:
                w.seq += 1
            with _lock:
                _own[w.watch_id] = (w, _Look())
                _save(w)
            state._log("relay_adopted")
    return others


def resume() -> None:
    """At server start: go on with the watches of an earlier server process."""
    if config()[0] is not None and _dir().is_dir():
        _ensure_thread()


def _ensure_thread() -> None:
    global _thread, _next_heartbeat
    with _lock:
        if _thread is None or not _thread.is_alive():
            _next_heartbeat = time.time() + HEARTBEAT_S  # a first signal starts a lease by itself
            _thread = threading.Thread(target=_run, daemon=True, name="relay")
            _thread.start()
    _wake.set()


def _round(now: float) -> bool:
    """One pass. → whether there is anything left to look after."""
    global _next_adopt, _next_look, _others_open
    _send_signals(now)  # first, so that a new watch is registered at once
    if now >= _next_adopt:
        _next_adopt = now + ADOPT_EVERY_S
        try:
            _others_open = _adopt(now)
        except OSError as e:
            state._log("relay_adopt_error", error=type(e).__name__)
    if now >= _next_look:  # a new watch wakes the thread, which must not shorten the time between two looks
        _next_look = now + POLL_S - 0.5
        _look_at_all(now)
    _send_signals(now)
    _heartbeat(now)
    with _lock:
        return bool(_own) or _others_open


def _run() -> None:
    global _thread
    while True:
        _wake.clear()
        try:
            busy = _round(time.time())
        except Exception as e:  # noqa: BLE001 — keep watching
            state._log("relay_error", error=type(e).__name__)
            busy = True
        with _lock:
            if not busy and not _own:
                _thread = None
                return
        _wake.wait(POLL_S)
