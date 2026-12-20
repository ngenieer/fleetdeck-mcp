"""Desktop dialog programs (fleetdeck/dialogs.py, ROADMAP §5): zenity → kdialog → yad, FLEETDECK_DESKTOP_DIALOG, each
program's command line, exit codes and timeout, and their use by the window-choice / close dialogs and the approval
channel. No dialog program is ever started: `which` and the runners are fakes, so this runs where none is installed.

    uv run pytest tests/test_dialogs.py
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-dialogs-")).resolve()
os.environ.update(FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_PROJECTS_DIR=str(TMP / "p"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "r"), FLEETDECK_NO_FALLBACK="1")
os.environ.pop("FLEETDECK_DESKTOP_DIALOG", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fleetdeck import approvals, dialogs, policy, state, tools  # noqa: E402

ENV = dict(os.environ)
ENVD = {"WAYLAND_DISPLAY": "wayland-0", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1/bus"}
SID = "11111111-1111-4111-8111-111111111111"


def only(*progs):
    have = set(progs) | {"gdbus"}
    return lambda p: f"/usr/bin/{p}" if p in have else None


# --- which program ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("installed, want", [
    (("zenity", "kdialog", "yad"), "zenity"), (("kdialog", "yad"), "kdialog"), (("yad",), "yad"), ((), None)])
def test_auto_tries_zenity_then_kdialog_then_yad(installed, want):
    assert dialogs.pick(only(*installed), env={}) == want


def test_a_chosen_program_is_used_alone(monkeypatch):
    assert dialogs.pick(only("zenity", "yad"), env={"FLEETDECK_DESKTOP_DIALOG": "yad"}) == "yad"
    assert dialogs.pick(only("zenity"), env={"FLEETDECK_DESKTOP_DIALOG": "kdialog"}) is None  # no fallback
    assert "kdialog is not installed" in dialogs.missing_reason({"FLEETDECK_DESKTOP_DIALOG": "KDialog"})
    assert dialogs.choice({"FLEETDECK_DESKTOP_DIALOG": "gtkdialog"}) == "auto"
    monkeypatch.setenv("FLEETDECK_DESKTOP_DIALOG", "gtkdialog")
    rep = tools._config_report()["desktop_dialog"]
    assert rep["value"] == "auto" and rep["from"] == "FLEETDECK_DESKTOP_DIALOG" and "unknown value" in rep["note"]


# --- command lines ---------------------------------------------------------------------------------------------------
def test_question_commands():
    z = dialogs.question_cmd("zenity", "T", "a <b>x</b>", "OK", "No", 30.9, default_cancel=True, emphasis="E")
    assert z[:2] == ["zenity", "--question"] and "--timeout=30" in z and "--default-cancel" in z
    assert "--text=a &lt;b&gt;x&lt;/b&gt;\n\n<b>E</b>" in z
    k = dialogs.question_cmd("kdialog", "T", "line1\n<i>2</i>", "OK", "No", 30)
    assert k[:7] == ["kdialog", "--title", "T", "--yes-label", "OK", "--no-label", "No"] and k[7] == "--yesno"
    assert k[8] == "<qt>line1<br>&lt;i&gt;2&lt;/i&gt;</qt>" and not any("timeout" in a for a in k)
    y = dialogs.question_cmd("yad", "T", "x", "OK", "No", 30)
    assert y[0] == "yad" and "--button=No:1" in y and "--button=OK:0" in y and "--timeout=30" in y
    with pytest.raises(ValueError):
        dialogs.question_cmd("xmessage", "T", "x", "OK", "No", 30)


def test_list_commands():
    rows = [(False, ["a", "ptyxis"]), (True, ["b", ""])]
    z = dialogs.list_cmd("zenity", "T", "pick", ["Name", "App"], rows, "Send", "Cancel", 50, quote="<msg>")
    assert z[:3] == ["zenity", "--list", "--radiolist"] and "--print-column=4" in z and "--hide-column=4" in z
    assert z[-8:] == ["FALSE", "a", "ptyxis", "0", "TRUE", "b", "", "1"] and any("&lt;msg&gt;" in a for a in z)
    y = dialogs.list_cmd("yad", "T", "pick", ["Name", "App"], rows, "Send", "Cancel", 50)
    assert y[:3] == ["yad", "--list", "--radiolist"] and "--button=Send:0" in y and y[-4:] == ["TRUE", "b", "", "1"]
    k = dialogs.list_cmd("kdialog", "T", "pick", ["Name", "App"], rows, "Send", "Cancel", 50)
    assert k[:7] == ["kdialog", "--title", "T", "--ok-label", "Send", "--cancel-label", "Cancel"]
    assert k[7] == "--radiolist" and k[-6:] == ["0", "a · ptyxis", "off", "1", "b", "on"]


@pytest.mark.parametrize("out, want", [("3\n", 3), ("3|\n", 3), ("", None), ("x|", None)])
def test_picked_row(out, want):
    assert dialogs.picked_row(out) == want


# --- exit codes and timeouts -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("prog, rc, want", [
    ("zenity", 0, "accept"), ("zenity", 1, "cancel"), ("zenity", 5, "timeout"), ("zenity", -15, "error"),
    ("kdialog", 0, "accept"), ("kdialog", 1, "cancel"), ("kdialog", 2, "cancel"), ("kdialog", 5, "error"),
    ("yad", 0, "accept"), ("yad", 1, "cancel"), ("yad", 252, "cancel"), ("yad", 70, "timeout"), ("yad", 5, "error"),
    ("zenity", None, "error")])
def test_exit_codes(prog, rc, want):
    assert dialogs.answer(prog, rc) == want


def test_zenity_early_timeout_code_is_a_cancel():
    assert dialogs.answer("zenity", 5, elapsed=3, seconds=55) == "cancel"   # zenity 4.2.1 (NOTES.md 12-10)
    assert dialogs.answer("zenity", 5, elapsed=55, seconds=55) == "timeout"


class Runner:
    def __init__(self, rc=0, out="", raise_timeout=False):
        self.rc, self.out, self.raise_timeout, self.calls = rc, out, raise_timeout, []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if self.raise_timeout:
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        return type("R", (), {"returncode": self.rc, "stdout": self.out})()


def test_run_ends_kdialog_at_the_deadline_and_gives_the_others_slack():
    r = Runner(raise_timeout=True)
    assert dialogs.run("kdialog", ["kdialog"], {}, 30, r)[0] == "timeout" and r.calls[0][1]["timeout"] == 30
    r = Runner(raise_timeout=True)
    assert dialogs.run("zenity", ["zenity"], {}, 30, r)[0] == "error" and r.calls[0][1]["timeout"] == 40
    assert dialogs.run("yad", ["yad"], {}, 30, Runner(rc=70))[0] == "timeout"
    assert dialogs.run("yad", ["yad"], {}, 30, Runner(rc=0, out="2|"))[:2] == ("accept", "2|")


# --- the window dialogs (policy) -------------------------------------------------------------------------------------
@pytest.fixture
def desktop(monkeypatch):
    monkeypatch.setattr(policy, "_native_env", lambda: dict(ENVD))
    monkeypatch.setattr(state, "NATIVE_TIMEOUT", 20)

    def use(prog, runner):
        monkeypatch.setattr(dialogs, "pick", lambda *a, **k: prog)
        monkeypatch.setattr(dialogs.subprocess, "run", runner)
        return runner
    return use


@pytest.mark.parametrize("prog, rc, want", [("kdialog", 1, "cancel"), ("yad", 252, "cancel"), ("yad", 70, "timeout"),
                                            ("zenity", 0, "accept")])
def test_close_confirmation_with_each_program(desktop, prog, rc, want):
    r = desktop(prog, Runner(rc=rc))
    assert policy._native_confirm("Close", "Close 'w'?", "Close", "Keep open") == want
    assert r.calls[0][0][0] == prog and r.calls[0][1]["env"] == ENVD


def test_kdialog_close_confirmation_times_out(desktop):
    desktop("kdialog", Runner(raise_timeout=True))
    assert policy._native_confirm("Close", "Close 'w'?", "Close", "Keep open") == "timeout"


def test_no_program_means_no_dialog(monkeypatch):
    monkeypatch.setattr(dialogs, "pick", lambda *a, **k: None)
    monkeypatch.setattr(policy, "_native_env", lambda: dict(ENVD))
    assert policy._native_dialog_available() is False and policy._native_confirm("t", "x", "a", "b") == "error"
    assert policy._native_choose([{"sid": SID}], None, "m") == ("error", None)


@pytest.mark.parametrize("prog, out", [("kdialog", "1\n"), ("yad", "1|\n"), ("zenity", "1\n")])
def test_window_choice_with_each_program(desktop, prog, out):
    opts = [{"window_name": "a", "host": "Ptyxis", "window_cwd": "/w/a"}, {"window_name": "b", "host": "tmux"}]
    r = desktop(prog, Runner(rc=0, out=out))
    action, chosen = policy._native_choose(opts, opts[0], "hello <there>")
    assert action == "accept" and chosen is opts[1] and r.calls[0][0][0] == prog
    assert not any("<there>" in a for a in r.calls[0][0]), "the message preview is escaped"


# --- the approval dialog -----------------------------------------------------------------------------------------------
class Proc:
    def __init__(self):
        self.returncode, self.terminated = None, False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        if self.returncode is None:
            self.returncode = -15

    kill = terminate

    def wait(self, timeout=None):
        return self.returncode


def test_approval_dialog_uses_the_installed_program(monkeypatch):
    monkeypatch.delenv("FLEETDECK_APPROVAL_DESKTOP", raising=False)
    seen = {}

    def popen(cmd, **kw):
        seen["cmd"] = cmd
        return Proc()
    no_lock = lambda *a, **k: type("R", (), {"returncode": 1, "stdout": ""})()  # noqa: E731 — no gdbus answer
    ch = approvals.DesktopChannel(lambda: ENVD, which=only("kdialog", "yad"), popen=popen, run=no_lock)
    assert ch.status()["available"] and ch.program() == "kdialog"
    rec, _ = approvals.new_request("grant", {"session_id": SID}, {}, ["Branch: <b>main</b>"], "Action: git push")
    ch.show(rec, 100)
    assert seen["cmd"][:3] == ["kdialog", "--title", f"fleetdeck approval {rec['match_code']}"]
    assert "--yesno" in seen["cmd"] and "&lt;b&gt;main" in seen["cmd"][-1]
    rep = approvals.DesktopChannel.describe({}, ch, {})
    assert rep["program"] == "kdialog" and rep["program_setting"] == "auto"
    monkeypatch.setenv("FLEETDECK_DESKTOP_DIALOG", "yad")
    assert approvals.DesktopChannel.describe(dict(os.environ), ch, {})["program"] == "yad"
    monkeypatch.delenv("FLEETDECK_DESKTOP_DIALOG")
    none = approvals.DesktopChannel(lambda: ENVD, which=only())
    assert not none.status()["available"] and "kdialog" in none.status()["reason"]


class ProgDesktop:
    """A dialog backend that reports a given program; the test sets the exit code."""

    def __init__(self, prog):
        self.prog, self.procs = prog, []

    def program(self):
        return self.prog

    def status(self):
        return {"available": True, "reason": None, "lock_detection": "gdbus"}

    def locked(self):
        return False

    def show(self, rec, seconds):
        self.procs.append(Proc())
        return self.procs[-1]

    @staticmethod
    def close(proc):
        proc.terminate()


def make(svc):
    return svc.create("grant", {"session_id": SID, "pid": 1, "proc_start": "1", "name": "w"}, {"branch": "main"},
                      "Action: git push", ["Branch: main"])


def wait_status(root, rid, want, t=3.0):
    end = time.time() + t
    while time.time() < end:
        if (approvals.load(root, rid) or {}).get("status") == want:
            return True
        time.sleep(0.01)
    return False


@pytest.mark.parametrize("prog, rc, want", [("yad", 252, "denied"), ("kdialog", 2, "denied"), ("yad", 0, "approved"),
                                            ("kdialog", 0, "approved")])
def test_approval_exit_codes_per_program(tmp_path, prog, rc, want):
    d = ProgDesktop(prog)
    svc = approvals.ApprovalService(tmp_path, desktop=d, dialog_poll=0.01,
                                    handlers={"grant": lambda r: {"ok": True, "status": approvals.APPROVED}})
    try:
        r = make(svc)
        d.procs[-1].returncode = rc
        assert wait_status(tmp_path, r["request_id"], want)
    finally:
        svc.stop()


def test_yad_timeout_code_leaves_the_request_to_expire(tmp_path):
    d = ProgDesktop("yad")
    svc = approvals.ApprovalService(tmp_path, desktop=d, dialog_poll=0.01, handlers={})
    try:
        r = make(svc)
        d.procs[-1].returncode = 70
        time.sleep(0.1)
        assert approvals.load(tmp_path, r["request_id"])["status"] == "pending"  # not a Deny; expires on time
    finally:
        svc.stop()


def test_kdialog_is_closed_when_the_request_expires(tmp_path):
    d = ProgDesktop("kdialog")
    svc = approvals.ApprovalService(tmp_path, desktop=d, dialog_poll=0.01, handlers={})
    try:
        r = make(svc)
        svc.clock = lambda: time.time() + 1000  # past expiry: kdialog has no timeout of its own
        assert wait_status(tmp_path, r["request_id"], "expired")
        end = time.time() + 2
        while not d.procs[-1].terminated and time.time() < end:
            time.sleep(0.01)
        assert d.procs[-1].terminated
    finally:
        svc.stop()
