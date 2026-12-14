"""A fake desktop dialog channel for the out-of-band approval tests (docs/oob-approval.md): records what would be
shown and lets a test press Approve/Deny. No real dialog ever appears on the screen."""
import threading


class FakeProc:
    def __init__(self):
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        if self.returncode is None:
            self.returncode = -15

    kill = terminate

    def wait(self, timeout=None):
        return self.returncode


class FakeDesktop:
    """auto="a"/"d": press Approve/Deny shortly after the dialog is shown."""

    PROGRAM = "zenity"

    def __init__(self, available=True, locked=False, auto=None, delay=0.1, fail_show=False):
        self.available, self.locked_value, self.auto, self.delay, self.fail_show = available, locked, auto, delay, fail_show
        self.procs, self.shown = [], []

    def status(self):
        return {"available": self.available, "reason": None if self.available else "no graphical session",
                "lock_detection": "gdbus"}

    def locked(self):
        return self.locked_value

    def show(self, rec, seconds):
        if self.fail_show:
            raise OSError("cannot start")
        proc = FakeProc()
        self.procs.append(proc)
        self.shown.append((dict(rec), seconds))
        if self.auto:
            threading.Timer(self.delay, lambda: self.press(self.auto, proc)).start()
        return proc

    def press(self, action="a", proc=None):
        proc = proc or self.procs[-1]
        if proc.returncode is None:
            proc.returncode = {"a": 0, "d": 1, "timeout": 5}.get(action, action)

    @staticmethod
    def close(proc):
        proc.terminate()
