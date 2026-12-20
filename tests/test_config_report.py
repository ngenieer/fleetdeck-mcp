"""self_check's "config" section: effective values and where they came from, and secrets never shown.

    uv run pytest tests/test_config_report.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-config-")).resolve()
for d in ("projects/p", "reg", "state", "home/Projects"):
    (TMP / d).mkdir(parents=True)
for k in [k for k in os.environ if k.startswith(("FLEETDECK_", "CLAUDE_" "CLI_MCP_"))]:
    del os.environ[k]
os.environ["FLEETDECK_APPROVAL_DESKTOP"] = "off"  # never a real approval dialog during tests
os.environ.update(HOME=str(TMP / "home"), SHELL="/bin/bash", FLEETDECK_PROJECTS_DIR=str(TMP / "projects"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "reg"), FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_NO_FALLBACK="1",
                  FLEETDECK_REMOTE_CONTROL="1")
os.environ["CLAUDE_" "CLI_MCP_DELIVERY"] = "helper"  # an old name, copied to FLEETDECK_DELIVERY at import
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck import terminals, tools  # noqa: E402

ENV = dict(os.environ)

SECRETS = {"FLEETDECK_NTFY_TOPIC": "topic-SECRET-1", "FLEETDECK_NTFY_TOKEN": "tk_SECRET-2",
           "FLEETDECK_NTFY_URL": "https://ntfy.SECRET-3.example", "FLEETDECK_TELEGRAM_TOKEN": "123:SECRET-4",
           "FLEETDECK_TELEGRAM_CHAT_ID": "SECRET-5", "FLEETDECK_WEBHOOK_URL": "https://hooks.SECRET-6.example/x",
           "FLEETDECK_WEBHOOK_TOKEN": "SECRET-7"}


def test_sources_new_old_default():
    c = tools.self_check()["config"]
    assert c["remote_control_default"] == {"value": True, "from": "FLEETDECK_REMOTE_CONTROL"}
    assert c["delivery"] == {"value": "helper", "from": "CLAUDE_" "CLI_MCP_DELIVERY"}  # old name still reported as such
    assert c["send_model"] == {"value": "haiku", "from": "default"}
    assert c["allowed_roots"] == {"value": [str(TMP / "home")], "from": "default"}
    assert c["default_cwd"]["value"] == str(TMP / "home/Projects")
    assert c["shell"] == {"value": "/bin/bash", "from": "$SHELL"}
    assert c["notify"]["backends"] == {"value": [], "from": "default"}
    assert c["notify"]["timeout"] == {"value": 3600, "from": "default"}
    assert c["notify"]["max_watches"] == {"value": 20, "from": "default"}
    assert set(c["notify"]["secrets"].values()) == {"not set"}


def test_explicit_settings(monkeypatch):
    monkeypatch.setenv("FLEETDECK_REMOTE_CONTROL", "0")
    monkeypatch.setenv("FLEETDECK_ALLOWED_ROOTS", str(TMP))
    monkeypatch.setenv("FLEETDECK_NOTIFY_TIMEOUT", "120")
    monkeypatch.setenv("FLEETDECK_NOTIFY_MAX_WATCHES", "5")
    monkeypatch.setenv("FLEETDECK_SHELL", "none")
    monkeypatch.setenv("FLEETDECK_TERMINAL", "tmux")
    monkeypatch.setattr(terminals.shutil, "which", lambda b: f"/usr/bin/{b}")
    c = tools._config_report()
    assert c["remote_control_default"] == {"value": False, "from": "FLEETDECK_REMOTE_CONTROL"}
    assert c["allowed_roots"] == {"value": [str(TMP)], "from": "FLEETDECK_ALLOWED_ROOTS"}
    assert c["notify"]["timeout"] == {"value": 120, "from": "FLEETDECK_NOTIFY_TIMEOUT"}
    assert c["notify"]["max_watches"] == {"value": 5, "from": "FLEETDECK_NOTIFY_MAX_WATCHES"}
    assert c["shell"]["from"] == "FLEETDECK_SHELL" and c["shell"]["value"].startswith("none")
    assert c["terminal"] == {"value": "tmux", "from": "FLEETDECK_TERMINAL"}


def test_secrets_never_shown(monkeypatch):
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("FLEETDECK_NOTIFY", "ntfy,telegram,webhook")
    sc = tools.self_check()
    c = sc["config"]
    assert c["notify"]["backends"]["value"] == ["ntfy", "telegram", "webhook"]
    assert c["notify"]["secrets"] == {k: "set" for k in SECRETS}
    dump = json.dumps(sc, ensure_ascii=False, default=str)
    assert "SECRET" not in dump  # no value of any secret anywhere in self_check


def test_existing_keys_kept():
    sc = tools.self_check()
    for k in ("cli_version", "known_good_version", "claude_binary", "registry", "transcripts", "delivery",
              "default_cwd", "server_code", "status", "effects"):
        assert k in sc, k
    assert "socket_delivery" not in sc  # the old pointer was removed after 0.1.x; the section is "delivery"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
