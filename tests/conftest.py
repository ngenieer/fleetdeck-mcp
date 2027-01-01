"""Each test file points the server at its own temporary folders through environment variables, then imports a fresh
server module (paths are read at import). Keep the files from seeing each other's environment: restore the original
environment before each file is imported, and switch to that file's own environment (its module-level ENV) while
its tests run."""
import os

import pytest

# Never let tests see a real approval bot: no secrets from the environment, and a config path that doesn't exist.
for _k in ("FLEETDECK_APPROVAL_TELEGRAM_TOKEN", "FLEETDECK_APPROVAL_TELEGRAM_CHAT_ID", "FLEETDECK_APPROVAL_TELEGRAM_USER_ID"):
    os.environ.pop(_k, None)
os.environ["FLEETDECK_APPROVAL_CONFIG"] = "/nonexistent/fleetdeck-tests/approval-telegram.json"
os.environ["FLEETDECK_APPROVAL_DESKTOP"] = "off"  # never a real dialog on the screen; tests use a fake desktop channel
# Nor the user's completion relay: off, and no key file even where a test turns it on
os.environ.pop("FLEETDECK_RELAY_URL", None)
os.environ["FLEETDECK_RELAY_KEY_FILE"] = "/nonexistent/fleetdeck-tests/relay-secrets.env"
_BASE = dict(os.environ)


def _set_env(env: dict) -> None:
    own = {k: v for k, v in os.environ.items() if k.startswith("PYTEST_")}  # pytest's bookkeeping, e.g. PYTEST_CURRENT_TEST
    os.environ.clear()
    os.environ.update({k: v for k, v in env.items() if not k.startswith("PYTEST_")})
    os.environ.update(own)


def pytest_collectstart(collector):
    if isinstance(collector, pytest.Module):
        _set_env(_BASE)


@pytest.fixture(autouse=True, scope="module")
def _module_env(request):
    env = getattr(request.module, "ENV", None)
    if env is not None:
        _set_env(env)
    yield
    _set_env(_BASE)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch, request):
    """No test reaches the real Telegram Bot API (e.g. the webhook check of a channel built from a patched config):
    the default opener fails, the way an offline machine would. Tests that need answers pass their own opener."""
    import urllib.request

    def refuse(*a, **k):
        raise OSError("network disabled in tests")
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    # a bot's webhook state is kept per process: start each test without it, in this file's own copy of the modules
    for v in list(vars(request.module).values()):
        name = getattr(v, "__name__", "")
        core = v if name == "fleetdeck.approvals" else getattr(v, "approvals", None) if name.startswith("fleetdeck") else None
        if core is not None and hasattr(core, "_channels"):
            core._channels.telegram.reset_webhook_state()
            break


@pytest.fixture(autouse=True)
def _not_inside_claude_code(monkeypatch, request):
    """The suite is often run from a Claude Code session, so the server's "inside Claude Code" check (fleetdeck/host.py)
    would see it and grant_action would refuse. Tests run as if served by Claude Desktop; test_host.py checks the
    detection itself through host.detect with a fake /proc and environment."""
    if request.node.get_closest_marker("live"):
        return
    for v in list(vars(request.module).values()):
        name = getattr(v, "__name__", "")
        h = v if name == "fleetdeck.host" else getattr(v, "host", None) if name.startswith("fleetdeck") else None
        if h is not None and getattr(h, "__name__", "") == "fleetdeck.host":
            monkeypatch.setattr(h, "claude_code", lambda: None)


# Programs that put something on the user's screen (a dialog, a notification, a terminal window) or reach into the
# desktop session (gdbus can open Ptyxis tabs). No test may start one for real: a test that does fails, and the
# program is not started. Tests that need them replace them (monkeypatch on the module's subprocess or a fake runner);
# only live tests (-m live, FLEETDECK_LIVE_TESTS=1) are exempt. Observed 12-16: a test whose CONFIRM_MODE patch hit
# another copy of the modules showed the real zenity "send a message" dialog on every full run.
SCREEN_PROGRAMS = frozenset({
    "zenity", "kdialog", "yad", "xmessage", "notify-send", "gdbus",
    "ptyxis", "gnome-terminal", "konsole", "kitty", "wezterm", "alacritty", "foot", "xterm", "tmux",
})


_FAKE_HOMES = (os.path.realpath(__import__("tempfile").gettempdir()), os.path.dirname(os.path.realpath(__file__)))


def _screen_program(args, env: dict | None = None) -> str | None:
    """The screen program `args` would start for real, or None. A stand-in with the same name in a temporary folder or
    under tests/ (e.g. the snapshot test's fake xterm) is not a real one."""
    import shutil
    argv = [args] if isinstance(args, (str, bytes, os.PathLike)) else list(args or [])
    if not argv:
        return None
    first = os.fsdecode(argv[0])
    if isinstance(args, str):
        first = first.split()[0] if first.split() else ""
    name = os.path.basename(first)
    if name not in SCREEN_PROGRAMS:
        return None
    path = first if os.sep in first else shutil.which(first, path=(env or os.environ).get("PATH"))
    real = os.path.realpath(path) if path else None
    if real and real.startswith(tuple(h + os.sep for h in _FAKE_HOMES)):
        return None
    return name


@pytest.fixture(autouse=True)
def _no_screen_programs(monkeypatch, request):
    if request.node.get_closest_marker("live"):
        yield
        return
    import subprocess
    started: list[str] = []
    real = subprocess.Popen

    class GuardedPopen(real):
        def __init__(self, args, *a, **kw):
            name = _screen_program(args, kw.get("env"))
            if name:
                started.append(name)
                raise FileNotFoundError(f"tests may not start {name} (it would show on the user's screen)")
            super().__init__(args, *a, **kw)
    monkeypatch.setattr(subprocess, "Popen", GuardedPopen)
    request.node.screen_programs_started = started  # for the guard's own test
    yield
    if started:
        pytest.fail(f"this test tried to start {sorted(set(started))} for real; replace it with a fake")
