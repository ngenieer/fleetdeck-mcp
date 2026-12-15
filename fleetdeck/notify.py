"""Completion notifications: when work handed over through fleetdeck finishes, push a short notice
(desktop, ntfy, Telegram, webhook). Off unless FLEETDECK_NOTIFY names at least one backend."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import policy, state
from .agents import claude

# ---------------------------------------------------------------------------
# Completion notifications: when work handed over through this server finishes, push a short notice.
# Watches run in background threads of this server process only — nothing is persisted, so a server restart
# ends them. Off unless FLEETDECK_NOTIFY names at least one backend.
# ---------------------------------------------------------------------------

NOTIFY_BACKENDS = ("desktop", "ntfy", "telegram", "webhook")
_NOTIFY_POLL = 5.0  # seconds between checks of a watched window/task


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.environ.get(name, default))))
    except ValueError:
        return default


def _notify_config() -> dict:
    """Read the notification settings from the environment (on every call). Secrets stay in here — never logged."""
    env = os.environ
    names = [n.strip().lower() for n in re.split(r"[,\s]+", env.get("FLEETDECK_NOTIFY", "")) if n.strip()]
    backends: list[str] = []
    problems: list[str] = []
    need = {"ntfy": ["FLEETDECK_NTFY_TOPIC"],
            "telegram": ["FLEETDECK_TELEGRAM_TOKEN", "FLEETDECK_TELEGRAM_CHAT_ID"],
            "webhook": ["FLEETDECK_WEBHOOK_URL"], "desktop": []}
    for n in names:
        if n not in NOTIFY_BACKENDS:
            problems.append(f"unknown backend {n!r} (use {', '.join(NOTIFY_BACKENDS)})")
            continue
        missing = [v for v in need[n] if not env.get(v)]
        if missing:
            problems.append(f"{n} is disabled: {', '.join(missing)} not set")
        elif n not in backends:
            backends.append(n)
    return {
        "backends": backends,
        "problems": problems,
        "timeout": _env_int("FLEETDECK_NOTIFY_TIMEOUT", 3600, 10, 7 * 86400),
        "max_watches": _env_int("FLEETDECK_NOTIFY_MAX_WATCHES", 20, 1, 500),
        "include_text": env.get("FLEETDECK_NOTIFY_INCLUDE_TEXT", "1") != "0",
    }


_STATE_VERB = {
    "done": "finished", "failed": "failed", "cancelled": "was cancelled",
    "waiting_for_user": "needs your confirmation", "interrupted": "was interrupted",
    "prompt_refused": "stopped (prompt refused)",
    "window_closed": "window closed", "timeout": "still running",
    "waiting_for_startup_prompt": "may be waiting on a startup question",
}
# A window fleetdeck opened that hasn't registered this long after opening gets one waiting_for_startup_prompt notice:
# it may be stopped on Claude Code's folder trust / MCP question, which only the user can answer. Once only, since it
# is a guess (the terminal's screen usually can't be read); the watch then goes on as usual.
STARTUP_NOTICE_AFTER_S = 45


def _short(text: str | None, n: int) -> str:
    t = state._norm(text or "")
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _first_line(text: str | None, n: int = 120) -> str:
    line = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
    return _short(line, n)


def _dur(seconds: float) -> str:
    s = int(max(0, seconds))
    h, m, s = s // 3600, s % 3600 // 60, s % 60
    return f"{h}h {m}m" if h else f"{m}m {s}s" if m else f"{s}s"


def _format_event(ev: dict, include_text: bool) -> tuple[str, str]:
    """→ (title, body) of a notification. ev: state, source, window, instruction, answer, elapsed_s, timeout_s."""
    st = ev["state"]
    title = f"Claude Code {_STATE_VERB.get(st, st)}: {_short(ev.get('window') or '?', 60)}"
    lines = []
    if include_text and ev.get("instruction"):
        lines.append(f"Instruction: {_short(ev['instruction'], 80)}")
    if include_text and ev.get("answer"):
        lines.append(f"{'Error' if st == 'failed' else 'Answer'}: {_first_line(ev['answer'])}")
    if ev.get("where") and st not in ("window_closed", "timeout"):
        lines.append(_short(ev["where"], 200))
    if st == "interrupted":
        lines.append("Interrupted in that window (Esc) before the answer finished." if ev.get("ended_by") == "interrupted"
                     else "A new instruction was typed in that window before the answer finished.")
    elif st == "prompt_refused":
        lines.append("A permission prompt was refused in that window, so its turn ended there.")
    elif st == "window_closed":
        lines.append("The window closed before the answer finished.")
    if st == "timeout":
        lines.append(f"Stopped watching after {_dur(ev.get('elapsed_s', 0))} (FLEETDECK_NOTIFY_TIMEOUT).")
    elif st == "waiting_for_user":
        lines.append(f"Waiting in that window after {_dur(ev.get('elapsed_s', 0))}. Approve or deny it there.")
    elif st == "waiting_for_startup_prompt":
        lines.append(f"Not started {_dur(ev.get('elapsed_s', 0))} after opening. " + (ev.get("note") or ""))
    else:
        lines.append(f"Took {_dur(ev.get('elapsed_s', 0))}.")
    return title, "\n".join(lines)


def _urgent(state: str) -> bool:
    return state in ("failed", "waiting_for_user", "window_closed", "waiting_for_startup_prompt")


# Request builders: pure functions (no I/O), so they can be tested without a network.
def _build_desktop(title: str, body: str, state: str) -> list[str]:
    return ["notify-send", "--app-name=fleetdeck",
            f"--urgency={'critical' if _urgent(state) else 'normal'}", "--", title, body]


def _build_ntfy(title: str, body: str, state: str, env=os.environ) -> dict:
    # JSON publishing (POST to the server root) avoids putting non-ASCII titles in HTTP headers.
    headers = {"Content-Type": "application/json"}
    if env.get("FLEETDECK_NTFY_TOKEN"):
        headers["Authorization"] = f"Bearer {env['FLEETDECK_NTFY_TOKEN']}"
    payload = {"topic": env["FLEETDECK_NTFY_TOPIC"], "title": title, "message": body,
               "priority": 4 if _urgent(state) else 3,
               "tags": ["warning" if _urgent(state) else "white_check_mark" if state == "done" else "hourglass"]}
    return {"url": env.get("FLEETDECK_NTFY_URL", "https://ntfy.sh").rstrip("/"), "headers": headers,
            "body": json.dumps(payload, ensure_ascii=False).encode()}


def _build_telegram(title: str, body: str, state: str, env=os.environ) -> dict:
    payload = {"chat_id": env["FLEETDECK_TELEGRAM_CHAT_ID"], "text": f"{title}\n{body}",
               "disable_web_page_preview": True}
    return {"url": f"https://api.telegram.org/bot{env['FLEETDECK_TELEGRAM_TOKEN']}/sendMessage",
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps(payload, ensure_ascii=False).encode()}


def _build_webhook(title: str, body: str, ev: dict, include_text: bool, env=os.environ) -> dict:
    headers = {"Content-Type": "application/json"}
    if env.get("FLEETDECK_WEBHOOK_TOKEN"):
        headers["Authorization"] = f"Bearer {env['FLEETDECK_WEBHOOK_TOKEN']}"
    payload = {"event": "fleetdeck.notification", "state": ev["state"], "source": ev.get("source"),
               "id": ev.get("id"), "window": ev.get("window"), "elapsed_s": round(ev.get("elapsed_s", 0)),
               "title": title, "message": body}
    if include_text:
        payload["instruction"] = _short(ev.get("instruction"), 300)
        payload["answer_first_line"] = _first_line(ev.get("answer"), 300) or None
    return {"url": env["FLEETDECK_WEBHOOK_URL"], "headers": headers,
            "body": json.dumps(payload, ensure_ascii=False).encode()}


_http_open = urllib.request.urlopen  # replaced in tests


def _post(req: dict) -> int:
    r = urllib.request.Request(req["url"], data=req["body"], headers=req["headers"], method="POST")
    with _http_open(r, timeout=10) as resp:
        return getattr(resp, "status", 200)


def _notify(ev: dict, cfg: dict | None = None) -> dict:
    """Send one event through every configured backend. Logs backend, state and outcome only — never URLs,
    tokens or chat IDs (a Telegram bot token is part of its URL)."""
    cfg = cfg or _notify_config()
    title, body = _format_event(ev, cfg["include_text"])
    results = {}
    for b in cfg["backends"]:
        try:
            if b == "desktop":
                r = subprocess.run(_build_desktop(title, body, ev["state"]), env=policy._native_env(),
                                   capture_output=True, timeout=10)
                results[b] = "ok" if r.returncode == 0 else f"exit {r.returncode}"
            else:
                req = (_build_ntfy(title, body, ev["state"]) if b == "ntfy"
                       else _build_telegram(title, body, ev["state"]) if b == "telegram"
                       else _build_webhook(title, body, ev, cfg["include_text"]))
                results[b] = f"http {_post(req)}"
        except urllib.error.HTTPError as e:
            results[b] = f"http {e.code}"
        except Exception as e:  # noqa: BLE001 — a failing backend must not stop the others; message may hold a URL
            results[b] = f"error {type(e).__name__}"
    state._log("notify", state=ev["state"], source=ev.get("source"), id=ev.get("id"), results=results)
    return results


def _watch_task(task_id: str, deadline: float, poll: float = _NOTIFY_POLL):
    """Yield the end event of a run_task task: done / failed / cancelled, or timeout."""
    meta = json.loads((claude._task_dir(task_id) / "meta.json").read_text())
    base = {"source": "run_task", "id": task_id, "instruction": meta.get("prompt"),
            "window": f"run_task in {Path(meta.get('cwd') or '?').name}"}
    t0 = meta.get("started_ts") or time.time()
    while True:
        st = claude._status(task_id)
        if st["status"] != "running":
            state = st["status"] if st["status"] in ("done", "failed", "cancelled") else "failed"
            yield {**base, "state": state, "answer": st.get("result") or st.get("error"),
                   "elapsed_s": time.time() - t0}
            return
        if time.time() >= deadline:
            yield {**base, "state": "timeout", "elapsed_s": time.time() - t0}
            return
        time.sleep(poll)


def _watch_window(sid: str, source: str, window: str, instruction: str, body: str | None, since_ts: float,
                  typed: str | None, deadline: float, poll: float = _NOTIFY_POLL, where: str | None = None):
    """Yield events for one message/first instruction in a window: waiting_for_user (each time it starts waiting),
    then exactly one end event: done / prompt_refused / interrupted / window_closed / timeout. Reuses _reply_scan; the transcript is
    only re-read when it has grown."""
    base = {"source": source, "id": sid, "window": window, "instruction": instruction}
    if where:
        base["where"] = where  # where the window can be found (e.g. which terminal tab), shown in the notice

    def reply_done() -> bool:  # asked by close_cli_window between this watch's polls (state._window_watch_pending)
        return bool(claude._reply_scan(claude._resolve_session(sid), body, since_ts, typed).get("done"))

    with state._watch_lock:
        state._watch_checks.setdefault(sid, []).append(reply_done)
    try:
        yield from _watch_window_loop(sid, base, body, since_ts, typed, deadline, poll)
    finally:
        with state._watch_lock:
            checks = state._watch_checks.get(sid, [])
            if reply_done in checks:
                checks.remove(reply_done)
            if not checks:
                state._watch_checks.pop(sid, None)


def _watch_window_loop(sid, base, body, since_ts, typed, deadline, poll):
    seen_open = was_waiting = startup_noted = bg_extended = False
    last_size, r = -1, {"found": False}
    while True:
        try:
            f = claude._resolve_session(sid)
            size = f.stat().st_size
            if size != last_size:
                last_size, r = size, claude._reply_scan(f, body, since_ts, typed)
        except (ValueError, OSError):
            pass  # a freshly opened window may have no transcript yet
        elapsed = time.time() - since_ts
        if r.get("background") and not bg_extended:
            # the turn ended with background work still running: the real answer comes when it finishes (ROADMAP §5)
            bg_extended, deadline = True, max(deadline, time.time() + claude.BACKGROUND_WAIT_MAX_S)
        if r.get("done"):
            # turn_end → done; prompt_refused → its own state; Esc or a newly typed instruction → interrupted
            ended = r.get("ended_by")
            st = {"turn_end": "done", "prompt_refused": "prompt_refused"}.get(ended, "interrupted")
            yield {**base, "state": st, "ended_by": ended, "answer": r.get("reply"), "elapsed_s": elapsed}
            return
        v = claude._open_sessions_registry().get(sid)
        seen_open = seen_open or v is not None
        if not seen_open and not startup_noted and last_size < 0 and elapsed >= STARTUP_NOTICE_AFTER_S:
            startup_noted = True
            sp = claude._startup_prompt_view(sid, state._opened_load().get(sid))
            if sp:
                yield {**base, "state": "waiting_for_startup_prompt", "elapsed_s": elapsed, "note": sp["note"],
                       **({"question": sp["question"]} if sp.get("question") else {})}
        waiting = bool(v) and v.get("window_status") == "waiting"
        if waiting and r.get("found") and not was_waiting:
            yield {**base, "state": "waiting_for_user", "answer": r.get("reply"), "elapsed_s": elapsed}
        was_waiting = waiting
        if seen_open and v is None:
            yield {**base, "state": "window_closed", "answer": r.get("reply"), "elapsed_s": elapsed}
            return
        if time.time() >= deadline:
            yield {**base, "state": "timeout", "elapsed_s": elapsed}
            return
        time.sleep(poll)


def _run_watch(key: str, events, cfg: dict) -> None:
    try:
        for ev in events:
            _notify(ev, cfg)
    except Exception as e:  # noqa: BLE001
        state._log("notify_watch_error", key=key, error=f"{type(e).__name__}: {e}")
    finally:
        with state._watch_lock:
            state._watches.pop(key, None)


def _start_watch(key: str, source: str, make_events, notify: bool) -> str | None:
    """Start a background watch if notifications are configured. Returns a short status for the tool result
    (None when the feature is off, so results stay exactly as before)."""
    cfg = _notify_config()
    if not cfg["backends"]:
        if cfg["problems"]:
            state._log("notify_config", problems=cfg["problems"])
        return None
    if not notify:
        return "off (notify=false)"
    with state._watch_lock:
        if key in state._watches:
            return "already watching"
        if len(state._watches) >= cfg["max_watches"]:
            state._log("notify_watch_skipped", key=key, active=len(state._watches))
            return f"not watching: {len(state._watches)} watches already active (FLEETDECK_NOTIFY_MAX_WATCHES)"
        state._watches[key] = {"source": source, "started": time.time()}
    events = make_events(time.time() + cfg["timeout"])
    threading.Thread(target=_run_watch, args=(key, events, cfg), daemon=True, name=f"notify-{key}").start()
    return f"watching; will notify via {', '.join(cfg['backends'])}"
