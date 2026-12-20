"""The desktop channel: a yes/no dialog the server shows on this computer's screen (docs/oob-approval.md §7a).

The model can't press it, so it is out of band like the phone; what the server can't know is whether the owner is in
front of the screen — hence other channels run alongside, and a locked screen gets no dialog.

The program is zenity, kdialog or yad (fleetdeck/dialogs.py: FLEETDECK_DESKTOP_DIALOG, else the first installed in
that order); their exit codes and timeouts are evened out there. kdialog has no timeout of its own: the watcher closes
the dialog when the request expires, as it does when another channel answers first.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from typing import Callable

from fleetdeck import approvals as core
from fleetdeck import dialogs

ENV_DESKTOP = "FLEETDECK_APPROVAL_DESKTOP"  # "off": never use the desktop dialog channel


class DialogProgram:
    """The dialog program: availability, lock state, show, close. `env_fn` returns the environment for the dialog
    (the server fills in the user session's display and bus when the MCP client started it without them —
    policy._native_env). Tests replace it with a fake that has the same four methods. `program()` is the program
    used now (dialogs.pick), re-read on every call so a changed setting or a newly installed program counts."""

    PROGRAM = dialogs.PROGRAMS[0]  # the first choice; kept for older callers — program() is what is used
    _SCREENSAVERS = (("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver"),
                     ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver", "org.freedesktop.ScreenSaver"))

    def __init__(self, env_fn: Callable[[], dict], which: Callable = shutil.which, run: Callable = subprocess.run,
                 popen: Callable = subprocess.Popen):
        self.env_fn, self.which, self.run, self.popen = env_fn, which, run, popen

    def status(self) -> dict:
        """{"available": bool, "reason": str|None, "lock_detection": "gdbus"|"unavailable"} — no values of variables."""
        env = self.env_fn()
        display = env.get("WAYLAND_DISPLAY") or env.get("DISPLAY")
        bus = env.get("DBUS_SESSION_BUS_ADDRESS")
        reason = ("turned off (FLEETDECK_APPROVAL_DESKTOP=off)" if os.environ.get(ENV_DESKTOP, "").lower() == "off" else
                  dialogs.missing_reason() if not self.program() else
                  "no graphical session (neither WAYLAND_DISPLAY nor DISPLAY)" if not display else
                  "no session bus (DBUS_SESSION_BUS_ADDRESS)" if not bus else None)
        return {"available": reason is None, "reason": reason,
                "lock_detection": "gdbus" if self.which("gdbus") and bus else "unavailable"}

    def program(self) -> str | None:
        return dialogs.pick(self.which)

    def locked(self) -> bool | None:
        """Is the screen locked? GNOME's (then freedesktop's) ScreenSaver.GetActive over the session bus.
        None = can't tell (then the dialog is shown: the phone goes along anyway)."""
        if not self.which("gdbus"):
            return None
        env = self.env_fn()
        for dest, path, iface in self._SCREENSAVERS:
            try:
                r = self.run(["gdbus", "call", "--session", "--dest", dest, "--object-path", path,
                              "--method", f"{iface}.GetActive"], env=env, capture_output=True, text=True, timeout=3,
                             stdin=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired):
                continue
            out = (r.stdout or "").strip().lower()
            if r.returncode == 0 and out.startswith("(true"):
                return True
            if r.returncode == 0 and out.startswith("(false"):
                return False
        return None

    def show(self, rec: dict, seconds: float):
        """Start the dialog (non-blocking). → the process; its exit code is read with dialogs.answer (Approve / Deny or
        closed / timed out, per program)."""
        prog = self.program()
        if prog is None:
            raise OSError(dialogs.missing_reason())
        cmd = dialogs.question_cmd(prog, f"fleetdeck approval {rec['match_code']}", core.render(rec), "Approve", "Deny",
                                   seconds, width=560, default_cancel=True,
                                   emphasis="The same request is on your phone; the first answer counts.")
        return self.popen(cmd, env=self.env_fn(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True)

    @staticmethod
    def close(proc) -> None:
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
        except OSError:
            pass


ZenityDialog = DialogProgram  # the name before kdialog and yad were added


class DesktopChannel:
    """The channel around a dialog backend (DialogProgram, or a fake). Also exposes the backend's status / locked /
    show / close, so `DesktopChannel(env_fn)` can be used directly to check the desktop (self_check)."""

    name, via, where, label = "desktop", "desktop", "on the desktop", "desktop dialog"
    title = "the desktop dialog"
    asked_where = "in a dialog on this computer's screen"
    ask_priority = 0                         # first: the dialog appears at once
    PROGRAM = DialogProgram.PROGRAM

    def __init__(self, env_fn: Callable[[], dict] | None = None, which: Callable = shutil.which,
                 run: Callable = subprocess.run, popen: Callable = subprocess.Popen, dialog=None,
                 dialog_poll: float = 0.5):
        self.dialog = dialog if dialog is not None else DialogProgram(env_fn, which, run, popen)
        self.dialog_poll = dialog_poll
        self.hub = None
        self._open: dict[str, object] = {}
        self._programs: dict[str, str] = {}  # request id → the program its dialog runs (exit codes differ)

    def program(self) -> str | None:
        """The dialog program in use now (a fake backend: its PROGRAM)."""
        p = getattr(self.dialog, "program", None)
        return p() if callable(p) else getattr(self.dialog, "PROGRAM", None)

    @classmethod
    def from_settings(cls, env, given: dict, tuning: dict):
        """given["desktop"]: a DesktopChannel or a dialog backend (None = off). Without it there is no desktop
        channel (the server passes one built with its session environment)."""
        d = given.get("desktop")
        if d is None:
            return None, {"available": False, "reason": "not set up"}
        ch = d if isinstance(d, cls) else cls(dialog=d)
        if "dialog_poll" in tuning:
            ch.dialog_poll = tuning["dialog_poll"]
        st = ch.status()
        return ch, {"available": st["available"], "reason": st["reason"]}

    @classmethod
    def describe(cls, env, ch, report: dict) -> dict:
        """The self_check section: available or not and why; unless turned off, the program, lock detection, whether
        the screen is locked now, and where the session variables came from (never their values)."""
        if ch is None:
            return {"available": False, "reason": report.get("reason") or "not set up"}
        st = ch.status()
        out = {"available": st["available"], **({"reason": st["reason"]} if st["reason"] else {})}
        if env.get(ENV_DESKTOP, "").lower() != "off":
            env_fn = getattr(ch.dialog, "env_fn", None)
            session = env_fn() if env_fn else {}
            out.update({"program": ch.program(), "program_setting": dialogs.choice(env),
                        "lock_detection": st.get("lock_detection"),
                        "screen_locked_now": ch.locked() if st["available"] else None,
                        "session_variables": {k: ("server environment" if env.get(k) else "filled in from the user session")
                                              for k in ("WAYLAND_DISPLAY", "DISPLAY", "DBUS_SESSION_BUS_ADDRESS")
                                              if session.get(k)}})
        return out

    # -- the backend
    def status(self) -> dict:
        return self.dialog.status()

    def locked(self) -> bool | None:
        return self.dialog.locked()

    def show(self, rec: dict, seconds: float):
        return self.dialog.show(rec, seconds)

    def close(self, proc) -> None:
        self.dialog.close(proc)

    # -- contract
    def attach(self, hub) -> None:
        self.hub = hub

    def ask(self, rec: dict, nonce: str) -> tuple[bool, str]:
        try:
            st = self.status()
            if not st["available"]:
                return False, f"unavailable ({st['reason']})"
            if self.locked() is True:
                return False, "skipped (screen locked)"
            prog = self.program() or dialogs.PROGRAMS[0]
            proc = self.show(rec, float(rec["expires_at"]) - self.hub.clock())
        except Exception as e:  # noqa: BLE001 — a broken dialog must not break the request
            core._log("approval_dialog_failed", request_id=rec["request_id"], error=type(e).__name__)
            return False, f"failed ({type(e).__name__})"
        self._open[rec["request_id"]] = proc
        self._programs[rec["request_id"]] = prog
        threading.Thread(target=self._watch, args=(rec["request_id"], proc), daemon=True,
                         name="fleetdeck-approval-dialog").start()
        return True, "shown"

    def withdraw(self, rid: str) -> None:
        proc = self._open.pop(rid, None)
        if proc is not None:
            self.close(proc)

    def finish(self, rec: dict) -> None:
        self.withdraw(rec["request_id"])

    def failing_since(self, t: float) -> bool:
        return False

    def stop(self) -> None:
        for rid in list(self._open):
            self.withdraw(rid)

    def _watch(self, rid: str, proc) -> None:
        """Wait for the dialog; close it as soon as the request is decided elsewhere or expires."""
        hub = self.hub
        while True:
            rc = proc.poll()
            if rc is not None:
                break
            r = core.load(hub.root, rid)
            if r is None or r.get("status") != core.PENDING or hub.stopped():
                self.withdraw(rid)
                return
            if float(r.get("expires_at", 0)) <= hub.clock():
                hub.expire_due()
                continue
            time.sleep(self.dialog_poll)
        self._open.pop(rid, None)
        ans = dialogs.answer(self._programs.pop(rid, dialogs.PROGRAMS[0]), rc)
        if ans == dialogs.ACCEPT:
            hub.decide(rid, "approve", self.via)
        elif ans == dialogs.CANCEL:
            hub.decide(rid, "deny", self.via)
        elif ans == dialogs.TIMEOUT:
            hub.expire_due()
        else:  # killed or failed: this channel is out for the request; another may still answer
            r = core.load(hub.root, rid)
            if r is None or r.get("status") != core.PENDING or hub.stopped():
                return  # closed by us after another channel answered
            core._log("approval_dialog_ended", request_id=rid, code=rc)
            hub.channel_lost(rid, self.name, "the desktop dialog failed")
