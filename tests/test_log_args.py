"""FLEETDECK_LOG_ARGS (ROADMAP §5): what the server log keeps of each tool call's arguments — redact (prompts, messages and
other long text as length + short hash; the default since 12-20), full (raw, only when set explicitly) or off
(argument names only). self_check's
config shows the mode and where it came from.

    uv run pytest tests/test_log_args.py
"""
import asyncio
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-logargs-")).resolve()
for d in ("projects/p", "reg", "state", "home/Projects"):
    (TMP / d).mkdir(parents=True)
os.environ.update(HOME=str(TMP / "home"), FLEETDECK_CWD=str(TMP / "home/Projects"),
                  FLEETDECK_ALLOWED_ROOTS=str(TMP), FLEETDECK_PROJECTS_DIR=str(TMP / "projects"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "reg"), FLEETDECK_STATE=str(TMP / "state"),
                  FLEETDECK_NO_FALLBACK="1")
for k in ("FLEETDECK_NOTIFY", "FLEETDECK_CLAUDE_BIN", "FLEETDECK_LOG_ARGS"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck import policy, state, tools  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run
SECRET = "deploy with token SECRET-XYZ and then tell nobody"
LONG = "a long free-text field " * 10  # 230 characters, not named prompt/message


@pytest.fixture
def calls(monkeypatch):
    """Call a tool through the server (the logging wrapper) and return the 'call' log record's fields."""
    monkeypatch.delenv("FLEETDECK_LOG_ARGS", raising=False)
    logged = []
    monkeypatch.setattr(state, "_log", lambda event, **kw: logged.append((event, kw)))

    def call(mode, name="suggest_window_setup", args=None):
        if mode is None:
            monkeypatch.delenv("FLEETDECK_LOG_ARGS", raising=False)
        else:
            monkeypatch.setenv("FLEETDECK_LOG_ARGS", mode)
        logged.clear()
        asyncio.run(tools.mcp.call_tool(name, args if args is not None else {"prompt": SECRET}))
        return next(kw for e, kw in logged if e == "call")
    return call


def test_unset_means_redact(calls):
    rec = calls(None)
    assert SECRET not in json.dumps(rec)
    want = f"<redacted: {len(SECRET)} chars, sha256 {hashlib.sha256(SECRET.encode()).hexdigest()[:12]}>"
    assert rec == {"tool": "suggest_window_setup", "args": {"prompt": want}}


@pytest.mark.parametrize("raw", ["", "   "])
def test_empty_value_means_redact(raw, monkeypatch):
    monkeypatch.setenv("FLEETDECK_LOG_ARGS", raw)
    assert policy._log_args_mode() == "redact"


def test_full_only_when_set_explicitly(calls):
    assert calls("full")["args"] == {"prompt": SECRET}


def test_redact_keeps_length_and_hash_only(calls):
    rec = calls("redact")
    assert SECRET not in json.dumps(rec)
    want = f"<redacted: {len(SECRET)} chars, sha256 {hashlib.sha256(SECRET.encode()).hexdigest()[:12]}>"
    assert rec == {"tool": "suggest_window_setup", "args": {"prompt": want}}


def test_redact_reduces_messages_and_long_text_but_keeps_short_fields():
    os.environ["FLEETDECK_LOG_ARGS"] = "redact"
    try:
        out = policy._logged_args({"message": "hi", "target": "1234abcd", "wait_reply_seconds": 0, "notes": LONG,
                                   "allowed_tools": ["Bash(git log:*)", LONG], "sender": None})["args"]
    finally:
        del os.environ["FLEETDECK_LOG_ARGS"]
    assert out["message"].startswith("<redacted: 2 chars"), "message is reduced whatever its length"
    assert out["target"] == "1234abcd" and out["wait_reply_seconds"] == 0 and out["sender"] is None
    assert out["notes"].startswith(f"<redacted: {len(LONG)} chars")
    assert out["allowed_tools"][0] == "Bash(git log:*)" and out["allowed_tools"][1].startswith("<redacted:")


def test_off_keeps_argument_names_only(calls):
    rec = calls("off")
    assert rec == {"tool": "suggest_window_setup", "arg_names": ["prompt"]}
    assert SECRET not in json.dumps(rec)


def test_unknown_value_redacts(calls):
    rec = calls("redcat")
    assert SECRET not in json.dumps(rec) and rec["args"]["prompt"].startswith("<redacted:")


def test_call_error_still_logged_without_arguments(calls, monkeypatch):
    monkeypatch.setenv("FLEETDECK_LOG_ARGS", "off")
    logged = []
    monkeypatch.setattr(state, "_log", lambda event, **kw: logged.append((event, kw)))
    with pytest.raises(Exception, match="cwd"):  # noqa: B017 — FastMCP wraps the ValueError
        asyncio.run(tools.mcp.call_tool("open_cli_window", {"prompt": SECRET}))  # no cwd: refused
    assert SECRET not in json.dumps(logged)


@pytest.mark.parametrize("mode,from_", [(None, "default"), ("redact", "FLEETDECK_LOG_ARGS"),
                                        ("full", "FLEETDECK_LOG_ARGS"), ("off", "FLEETDECK_LOG_ARGS")])
def test_self_check_reports_log_args(mode, from_, monkeypatch):
    if mode:
        monkeypatch.setenv("FLEETDECK_LOG_ARGS", mode)
    else:
        monkeypatch.delenv("FLEETDECK_LOG_ARGS", raising=False)
    assert tools.self_check()["config"]["log_args"] == {"value": mode or "redact", "from": from_}


def test_self_check_notes_an_unknown_value(monkeypatch):
    monkeypatch.setenv("FLEETDECK_LOG_ARGS", "redcat")
    c = tools.self_check()["config"]["log_args"]
    assert c["value"] == "redact" and "unknown value" in c["note"] and "redcat" not in c["note"]
