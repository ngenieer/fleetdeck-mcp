"""Misspelled settings in self_check (fleetdeck/setting_names.py), and its list of names against the code and the README.

    uv run pytest tests/test_setting_names.py
"""
import ast
import json
import os
import re
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="ccm-names-")).resolve()
for d in ("projects/p", "reg", "state", "home/Projects"):
    (TMP / d).mkdir(parents=True)
for k in [k for k in os.environ if k.startswith(("FLEETDECK_", "CLAUDE_" "CLI_MCP_"))]:
    del os.environ[k]
os.environ["FLEETDECK_APPROVAL_DESKTOP"] = "off"  # never a real approval dialog during tests
os.environ.update(HOME=str(TMP / "home"), SHELL="/bin/bash", FLEETDECK_PROJECTS_DIR=str(TMP / "projects"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "reg"), FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_NO_FALLBACK="1")
sys.path.insert(0, str(ROOT))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck import setting_names, state, tools  # noqa: E402

ENV = dict(os.environ)
SECRET = "https://SECRET-value.example"


def names_in_code() -> set[str]:
    """Every setting the package names: "FLEETDECK_X" as a whole string, and the suffix in ENV_PREFIX + "X",
    _setting(…, "X"), _mode_setting(…, "X", …), _env_source("X") and the lists of secrets."""
    found = set()
    for file in (ROOT / "fleetdeck").rglob("*.py"):
        if file.name == "setting_names.py":
            continue
        for n in ast.walk(ast.parse(file.read_text())):
            texts: list = []
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and re.fullmatch(r"FLEETDECK_[A-Z0-9_]*[A-Z0-9]", n.value):
                found.add(n.value.removeprefix("FLEETDECK_"))
            elif isinstance(n, ast.BinOp) and ast.unparse(n.left).endswith("ENV_PREFIX"):
                texts = [n.right]
            elif isinstance(n, ast.Call) and ast.unparse(n.func).split(".")[-1] in ("_setting", "_mode_setting", "_env_source"):
                texts = n.args[:2]
            elif isinstance(n, ast.Assign) and ast.unparse(n.targets[0]).endswith("_SECRET_ENV"):
                texts = n.value.elts
            found |= {t.value for t in texts if isinstance(t, ast.Constant) and isinstance(t.value, str)
                      and re.fullmatch(r"[A-Z][A-Z0-9_]*", t.value)}
    return found


def test_the_list_matches_the_code():
    assert sorted(names_in_code()) == sorted(setting_names.KNOWN)
    assert len(set(setting_names.KNOWN)) == len(setting_names.KNOWN)


def test_the_list_matches_the_readme_table():
    section = (ROOT / "README.md").read_text().split("### Environment variables")[1].split("\n## ")[0]
    first_cells = "".join(ln.split("|")[1] for ln in section.splitlines() if ln.startswith("| `FLEETDECK_"))
    assert sorted(re.findall(r"FLEETDECK_(\w+)", first_cells)) == sorted(setting_names.KNOWN)


@pytest.mark.parametrize("name, similar", [
    ("FLEEDECK_RELAY_URL", "FLEETDECK_RELAY_URL"),  # the real case
    ("FLEETDEK_CWD", "FLEETDECK_CWD"),
    ("FLEETDCEK_RELAY_KEY_FILE", "FLEETDECK_RELAY_KEY_FILE"),
    ("FLEET_DECK_RELAY_URL", "FLEETDECK_RELAY_URL"),
    ("FLEETDECKRELAY_URL", "FLEETDECK_RELAY_URL"),
    ("FLEETDECK-RELAY-URL", "FLEETDECK_RELAY_URL"),
    ("fleetdeck_relay_url", "FLEETDECK_RELAY_URL"),
    ("FLEEDECK_RELAY_ULR", "FLEETDECK_RELAY_URL"),  # both halves wrong
    ("FLEETDECK_RELAY", "FLEETDECK_RELAY_URL"),
    ("FLEETDECK_RELAY_URl", "FLEETDECK_RELAY_URL"),
    ("FLEETDECK_ALLOW_ROOTS", "FLEETDECK_ALLOWED_ROOTS"),
    ("FLEETDECK_XYZZY", None),  # nothing like it, but the prefix is ours
    ("CLAUDE_" "CLI_MCP_ALLOWED_ROOT", "FLEETDECK_ALLOWED_ROOTS"),
])
def test_misspelled(name, similar):
    assert setting_names.unknown({name: SECRET}) == [{"name": name, "similar": similar}]


@pytest.mark.parametrize("name", [
    "RELAY_URL", "TELEGRAM_TOKEN", "SHELL", "TERMINAL", "STATE", "CWD", "FLEET_URL", "FLEET_RELAY_URL", "DECK_STATE",
    "FLEETCTL_TOKEN", "FLEETDESK_API_KEY", "STEAMDECK_TERMINAL", "FLEETDECK", "CLAUDE_CODE_SHELL", "CLAUDE_BIN", "_", "",
])
def test_other_programs_variables_arent_reported(name):
    assert setting_names.unknown({name: SECRET}) == []


def test_real_names_arent_reported():
    assert setting_names.unknown({p + k: "x" for k in setting_names.KNOWN for p in (state.ENV_PREFIX, state.LEGACY_ENV_PREFIX)}) == []


def test_a_misspelled_old_name_is_reported_once(monkeypatch):
    old = state.LEGACY_ENV_PREFIX + "PLACMENT"
    env = {old: SECRET}
    monkeypatch.setattr(state, "_LEGACY_ENV", state._apply_legacy_env(env))
    assert len(env) == 2 and setting_names.unknown(env) == [{"name": old, "similar": "FLEETDECK_PLACEMENT"}]


def test_self_check_tells_why_the_relay_is_off(monkeypatch):
    sc = tools.self_check()
    assert sc["config"]["unknown_names"] == [] and "config_warning" not in sc
    assert sc["config"]["relay"]["why_off"] == "FLEETDECK_RELAY_URL isn't set"
    monkeypatch.setenv("FLEEDECK_RELAY_URL", SECRET)
    sc = tools.self_check()
    assert sc["config"]["unknown_names"] == [{"name": "FLEEDECK_RELAY_URL", "similar": "FLEETDECK_RELAY_URL"}]
    assert "did you mean FLEETDECK_RELAY_URL?" in sc["config_warning"]["FLEEDECK_RELAY_URL"]
    relay = sc["config"]["relay"]
    assert relay["on"] is False and "FLEEDECK_RELAY_URL looks like a misspelling" in relay["why_off"]
    assert "SECRET" not in json.dumps(sc)
