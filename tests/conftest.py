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
