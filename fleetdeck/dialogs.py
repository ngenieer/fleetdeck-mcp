"""Desktop dialog programs: zenity, kdialog (KDE) or yad, behind one small interface.

Used by the window-choice and close-confirmation dialogs (policy._native_choose / _native_confirm) and by the
approval channel's dialog (approval_channels/desktop.py). Which program: FLEETDECK_DESKTOP_DIALOG —
`auto` (default: the first installed of zenity, kdialog, yad), or `zenity` / `kdialog` / `yad` to use only that one
(not installed → no dialog; there is no fallback to another program). An unknown value counts as `auto`, and
self_check (config.desktop_dialog) says so.

How the three differ, and how it is evened out here:

| | zenity | kdialog | yad |
|---|---|---|---|
| OK / Yes | 0 | 0 | 0 (the code given to the button) |
| Cancel / No | 1 | 1 (2 for cancel in some dialogs) | 1 (the code given to the button) |
| Window closed / Esc | 1 | 1 or 2 | 252 |
| Timed out | 5 (`--timeout`; 4.2.1 also returns 5 for Cancel — NOTES.md 12-10, so an early 5 counts as Cancel) | no timeout option: the caller ends it at the deadline | 70 (`--timeout`) |
| Text markup | Pango (escaped here) | Qt rich text (escaped, wrapped in <qt>) | Pango (escaped here) |
| Radio list | `--list --radiolist`, columns, hidden key column | `--radiolist text key label on/off …` (one label per row) | `--list --radiolist`, columns, hidden key column |

Standard library only.
"""

from __future__ import annotations

import html
import os
import shutil
import subprocess
import time
from typing import Callable

ENV = "FLEETDECK_DESKTOP_DIALOG"
PROGRAMS = ("zenity", "kdialog", "yad")  # the order auto tries them in
CHOICES = ("auto", *PROGRAMS)

ACCEPT, CANCEL, TIMEOUT, ERROR = "accept", "cancel", "timeout", "error"
# exit code → answer, per program (anything else is an error: killed, crashed, no display)
_CODES = {
    "zenity": {0: ACCEPT, 1: CANCEL, 5: TIMEOUT},
    "kdialog": {0: ACCEPT, 1: CANCEL, 2: CANCEL},
    "yad": {0: ACCEPT, 1: CANCEL, 252: CANCEL, 70: TIMEOUT},
}


def choice(env=os.environ) -> str:
    """The FLEETDECK_DESKTOP_DIALOG setting as used: auto, zenity, kdialog or yad (unknown → auto)."""
    v = (env.get(ENV) or "auto").strip().lower() or "auto"
    return v if v in CHOICES else "auto"


def pick(which: Callable = shutil.which, env=os.environ) -> str | None:
    """The program to use now, or None when the chosen one (or, for auto, every one) isn't installed."""
    c = choice(env)
    for prog in (PROGRAMS if c == "auto" else (c,)):
        if which(prog):
            return prog
    return None


def missing_reason(env=os.environ) -> str:
    c = choice(env)
    if c == "auto":
        return "dialog program not installed (none of zenity, kdialog, yad)"
    return f"{c} is not installed ({ENV}={c})"


def _markup(prog: str, text: str, emphasis: str | None = None, quote: str | None = None) -> str:
    """The dialog text with every given string escaped, so a window name or a message can't add markup or links.
    emphasis: a bold paragraph after the text; quote: a monospace paragraph at the end."""
    e = html.escape
    if prog == "kdialog":
        body = e(text).replace("\n", "<br>")
        if emphasis:
            body += "<br><br><b>" + e(emphasis) + "</b>"
        if quote:
            body += "<br><br><tt>" + e(quote).replace("\n", "<br>") + "</tt>"
        return "<qt>" + body + "</qt>"
    return (e(text) + (f"\n\n<b>{e(emphasis)}</b>" if emphasis else "") +
            (f"\n\n<tt>{e(quote)}</tt>" if quote else ""))


def question_cmd(prog: str, title: str, text: str, ok: str, cancel: str, seconds: float, width: int = 520,
                 emphasis: str | None = None, default_cancel: bool = False) -> list[str]:
    """argv for a yes/no question. kdialog gets no timeout (it has none): end it at the deadline."""
    t = max(1, int(seconds))
    body = _markup(prog, text, emphasis)
    if prog == "zenity":
        return ["zenity", "--question", f"--title={title}", f"--text={body}", f"--ok-label={ok}",
                f"--cancel-label={cancel}", *(["--default-cancel"] if default_cancel else []), f"--width={width}",
                f"--timeout={t}"]
    if prog == "kdialog":
        return ["kdialog", "--title", title, "--yes-label", ok, "--no-label", cancel, "--yesno", body]
    if prog == "yad":
        return ["yad", f"--title={title}", f"--text={body}", "--image=dialog-question", f"--button={cancel}:1",
                f"--button={ok}:0", f"--width={width}", f"--timeout={t}", "--center"]
    raise ValueError(f"unknown dialog program {prog!r}")


def list_cmd(prog: str, title: str, text: str, columns: list[str], rows: list[tuple[bool, list[str]]], ok: str,
             cancel: str, seconds: float, width: int = 1150, height: int = 460, emphasis: str | None = None,
             quote: str | None = None) -> list[str]:
    """argv for a single-choice list. rows: (preselected, [column values]); the answer is the row's index (as text).
    kdialog shows one label per row: the column values joined with " · "."""
    t = max(1, int(seconds))
    if prog == "kdialog":
        cmd = ["kdialog", "--title", title, "--ok-label", ok, "--cancel-label", cancel, "--radiolist",
               _markup(prog, text, emphasis, quote)]
        for i, (on, vals) in enumerate(rows):
            cmd += [str(i), " · ".join(v for v in vals if v), "on" if on else "off"]
        return cmd
    key = len(columns) + 2  # Pick, the columns, then the hidden key column
    body = _markup(prog, text, emphasis, quote)
    if prog == "zenity":
        cmd = ["zenity", "--list", "--radiolist", f"--title={title}", f"--text={body}", "--column=Pick",
               *[f"--column={c}" for c in columns], "--column=key", f"--print-column={key}", f"--hide-column={key}",
               f"--width={width}", f"--height={height}", f"--ok-label={ok}", f"--cancel-label={cancel}",
               f"--timeout={t}"]
    elif prog == "yad":
        cmd = ["yad", "--list", "--radiolist", f"--title={title}", f"--text={body}", "--column=Pick",
               *[f"--column={c}" for c in columns], "--column=key", f"--print-column={key}", f"--hide-column={key}",
               f"--width={width}", f"--height={height}", f"--button={cancel}:1", f"--button={ok}:0",
               f"--timeout={t}", "--center"]
    else:
        raise ValueError(f"unknown dialog program {prog!r}")
    for i, (on, vals) in enumerate(rows):
        cmd += ["TRUE" if on else "FALSE", *vals, str(i)]
    return cmd


def answer(prog: str, rc: int | None, elapsed: float | None = None, seconds: float | None = None) -> str:
    """→ accept | cancel | timeout | error from a program's exit code. zenity's 5 before the deadline is a Cancel."""
    a = _CODES.get(prog, {}).get(rc, ERROR) if rc is not None else ERROR
    if prog == "zenity" and rc == 5 and elapsed is not None and seconds is not None and elapsed < seconds - 1:
        return CANCEL
    return a


def has_timeout(prog: str) -> bool:
    """Whether the program ends itself at the deadline (kdialog doesn't)."""
    return prog != "kdialog"


def run(prog: str, cmd: list[str], env: dict, seconds: float, runner: Callable | None = None) -> tuple[str, str, int | None]:
    """Run a dialog to its end. → (answer, stdout, exit code). A program without its own timeout is ended at the
    deadline (→ timeout); one with its own gets 10 s of slack before that counts as an error."""
    limit = seconds + 10 if has_timeout(prog) else seconds
    runner = runner or subprocess.run
    t0 = time.monotonic()
    try:
        r = runner(cmd, env=env, capture_output=True, text=True, timeout=limit, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return (ERROR if has_timeout(prog) else TIMEOUT), "", None
    except OSError:
        return ERROR, "", None
    return answer(prog, r.returncode, time.monotonic() - t0, seconds), r.stdout or "", r.returncode


def picked_row(stdout: str) -> int | None:
    """The row index a list dialog printed (zenity "3", yad "3|", kdialog "3"), or None."""
    s = (stdout or "").strip().split("|")[0].strip()
    return int(s) if s.isdigit() else None
