"""The setup guides against the code and each other: same commands in English and Korean, real setting names, links and
anchors that exist, JSON that parses, and a config check that prints no value.

    uv run pytest tests/test_docs.py
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from fleetdeck import relay, setting_names

ROOT = Path(__file__).resolve().parents[1]
GUIDES = ("README.md", "README.ko.md", "relay/README.md", "relay/README.ko.md")
if not (ROOT / "relay").is_dir():
    pytest.skip("the relay folder is only in the repository", allow_module_level=True)


def text(name: str) -> str:
    return (ROOT / name).read_text()


def blocks(name: str, *languages: str) -> list[tuple[str, str]]:
    """The fenced blocks as (language, content), without the indentation of a list."""
    found = re.findall(r"^( *)```(\w*)\n(.*?)^\1```$", text(name), re.S | re.M)
    return [(lang, re.sub(rf"^{indent}", "", body, flags=re.M)) for indent, lang, body in found
            if not languages or lang in languages]


def anchors(path: Path) -> set[str]:
    """As GitHub makes them from headings."""
    body = re.sub(r"^( *)```.*?^\1```$", "", path.read_text(), flags=re.S | re.M)
    heads = (re.sub(r"\[([^]]*)\]\([^)]*\)", r"\1", h).strip().lower() for h in re.findall(r"^#+ (.*)$", body, re.M))
    return {re.sub(r"[^\w\- ]", "", h).replace(" ", "-") for h in heads}


def test_the_relay_guides_have_the_same_commands():
    commands = blocks("relay/README.md", "sh", "json")
    assert len(commands) > 15 and blocks("relay/README.ko.md", "sh", "json") == commands
    assert len(blocks("relay/README.ko.md", "text")) == len(blocks("relay/README.md", "text"))


def test_the_korean_readme_has_the_quick_starts_commands():
    start = text("README.md").split("## Quick start")[1].split("\n### ")[0]
    commands = blocks("README.ko.md", "sh", "json")
    assert len(commands) == 3 and all(body in start for _, body in commands)


@pytest.mark.parametrize("name", ["relay/README.md", "README.md"])
def test_both_languages_name_the_same_things(name):
    """Inline code that is a setting, a key, a self_check field or an address: the same set in the relay guides; the
    Korean README is shorter, so there it only has to be known to the English one."""
    def names(n):
        return {c for c in re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", text(n), flags=re.S))
                if re.search(r"[A-Z]{3,}_|[a-z]_[a-z]|^config|<relay|^~/", c)}
    en, ko = names(name), names(name.replace(".md", ".ko.md"))
    if name == "README.md":
        assert not [c for c in ko if c not in text(name)]
    else:
        assert ko == en


@pytest.mark.parametrize("name", GUIDES)
def test_settings_exist(name):
    used = set(re.findall(r"\bFLEETDECK_[A-Z0-9_]*[A-Z0-9]\b", text(name)))
    assert used - {"FLEETDECK_" + k for k in setting_names.KNOWN} <= {"FLEETDECK_LIVE_TESTS"}  # the tests' own


@pytest.mark.parametrize("name", GUIDES)
def test_links(name):
    for target in re.findall(r"\]\(([^)\s]+)\)", text(name)):
        if target.startswith("http"):
            continue
        file, _, anchor = target.partition("#")
        path = ((ROOT / name).parent / file).resolve() if file else ROOT / name
        assert path.exists(), target
        assert not anchor or anchor in anchors(path), target


@pytest.mark.parametrize("name", GUIDES)
def test_json_and_private_values(name):
    for _, body in blocks(name, "json"):
        server = json.loads(body)["mcpServers"]["fleetdeck"]
        assert "fleetdeck-mcp" in server["args"]
    assert not re.search(r"/home/\w|claude\.ai/code/session", text(name))
    assert set(re.findall(r"https://([^\s/`]*workers\.dev)", text(name))) <= {"fleetdeck-relay.<your-subdomain>.workers.dev"}


def test_the_relay_guide_matches_the_relay():
    guide = text("relay/README.md")
    assert str(relay.NEEDS_USER_AFTER_S) + " seconds" in guide and "~/.config/fleetdeck/relay-secrets.env" in guide
    assert json.loads(text("relay/package.json"))["engines"]["node"].removeprefix(">=") in guide
    for script in set(re.findall(r"scripts/[\w-]+\.js", guide)):
        assert (ROOT / "relay" / script).exists()


def run_config_check(home: Path, server: dict) -> subprocess.CompletedProcess:
    script = next(b for _, b in blocks("relay/README.md", "sh") if "claude_desktop_config.json" in b)
    config = home / ".config/Claude/claude_desktop_config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"mcpServers": {"fleetdeck": server}}))
    r = subprocess.run([sys.executable, "-c", script.split("<<'EOF'\n")[1].split("\nEOF")[0]], env={"HOME": str(home)},
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r


@pytest.mark.parametrize("url, verdict", [
    ("https://r.SECRET.example", "looks right"), ("https://r.SECRET.example/mcp", "MISSING OR WRONG"),
    ("<relay-address>", "MISSING OR WRONG"), (None, "MISSING OR WRONG")])
def test_the_config_check_prints_no_value(tmp_path, url, verdict):
    env = {"FLEETDECK_CWD": "/SECRET", **({"FLEETDECK_RELAY_URL": url} if url else {"FLEEDECK_RELAY_URL": "https://SECRET"})}
    r = run_config_check(tmp_path, {"command": "uvx", "env": env})
    assert f"relay address: {verdict}" in r.stdout and "SECRET" not in r.stdout + r.stderr
    assert all(name in r.stdout for name in env)


@pytest.mark.parametrize("command, verdict", [("/SECRET/uvx", "is a full path"), ("uvx", "NOT A FULL PATH"),
                                              ("~/SECRET/uvx", "NOT A FULL PATH"), ("<path-to-uvx>", "NOT A FULL PATH")])
def test_the_config_check_looks_at_the_command(tmp_path, command, verdict):
    r = run_config_check(tmp_path, {"command": command})
    assert f"command: {verdict}\n" in r.stdout and "SECRET" not in r.stdout + r.stderr
