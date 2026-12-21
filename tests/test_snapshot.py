"""Snapshot of every MCP tool's result, through a real MCP client session, against a fake home folder, sample
transcripts and a fake `claude` (tests/fakes/fake_claude.py) — no real Claude Code, terminal or network.

Recorded before the package split (docs/adapters.md §7 step 1) so the split can be checked byte for byte: the tool
list (names, descriptions, input schemas) and each call's result must stay identical. Values that change from run to
run (times, pids, generated ids, temp paths, the host app, the code fingerprint) are normalized.

Uses no monkeypatching and no internal names, so the same test runs unchanged on any module layout.
Leaves nothing behind: fake windows run in their own process groups and are ended as a group, the temporary home
is removed, and a module fixture fails the run if any process started from it is still alive afterwards.
Re-record (only when a change is meant to alter results): FLEETDECK_UPDATE_SNAPSHOT=1 pytest tests/test_snapshot.py,
on mcp 1.x. Runs on mcp 1.x and 2.x against the same file (see _expected for the one difference 2.x is allowed)."""
import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

UPDATE = os.environ.get("FLEETDECK_UPDATE_SNAPSHOT") == "1"  # read before the FLEETDECK_* variables are cleared
HOME = Path(tempfile.mkdtemp(prefix="fdsnap-"))
for k in [k for k in os.environ if k.startswith(("FLEETDECK_", "CLAUDE_" "CLI_MCP_"))]:
    del os.environ[k]
os.environ["FLEETDECK_APPROVAL_DESKTOP"] = "off"  # never a real approval dialog during tests
BIN = HOME / "bin"
BIN.mkdir()
FAKE = BIN / "claude"
FAKE.write_text(f"#!{sys.executable}\n" + (Path(__file__).parent / "fakes/fake_claude.py").read_text())
FAKE.chmod(0o755)
# A stand-in terminal named xterm: it runs the window's command as its child, so fleetdeck's host-app detection (which
# walks up the parent processes) finds "xterm" on any machine instead of whatever runs the tests.
TERM = BIN / "xterm"
TERM.write_text(f"#!{sys.executable}\nimport subprocess, sys\nsys.exit(subprocess.call(sys.argv[1:]))\n")
TERM.chmod(0o755)
os.environ.update({
    "HOME": str(HOME),
    "FLEETDECK_STATE": str(HOME / ".local/state/fleetdeck"),
    "FLEETDECK_PROJECTS_DIR": str(HOME / ".claude/projects"),
    "FLEETDECK_REGISTRY_DIR": str(HOME / ".claude/sessions"),
    "FLEETDECK_CLAUDE_BIN": str(FAKE),
    "FLEETDECK_CONFIRM": "auto",
    "FLEETDECK_TERMINAL_CMD": f"{TERM} {{cmd}}",
    "FLEETDECK_SHELL": "none",
    "FLEETDECK_NO_FALLBACK": "1",
    "FLEETDECK_TERMINAL_SCOPE": "0",  # don't put the fake terminal in a real systemd scope
})
for m in [m for m in sys.modules if m == "fleetdeck_mcp" or m == "fleetdeck" or m.startswith("fleetdeck.")]:
    del sys.modules[m]  # a fresh server module for this file (paths are read at import)
import pytest  # noqa: E402
from mcp import types  # noqa: E402

try:  # mcp 1.x
    from mcp.shared.memory import create_connected_server_and_client_session  # noqa: E402
except ImportError:  # mcp 2.x: the helper is gone; Client(server) connects in-process. mode="legacy" = the 1.x
    from mcp.client import Client  # noqa: E402  initialize handshake, which keeps server-initiated elicitation working

    def create_connected_server_and_client_session(server, **kw):
        return Client(server, mode="legacy", **kw)

import fleetdeck_mcp  # noqa: E402
from fleetdeck import host  # noqa: E402,F401 — conftest stubs host.claude_code: results don't depend on what runs the tests
from fleetdeck.mcp_compat import MCP2  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run
SNAPSHOT = Path(__file__).parent / "snapshots/tools.json"

SID_A = "11111111-1111-4111-8111-111111111111"
SID_B = "22222222-2222-4222-8222-222222222222"
SID_BG = "33333333-3333-4333-8333-333333333333"


def _procs_from_home() -> list[int]:
    """Live processes started from the temporary home's bin/ (fake claude, fake terminal). Zombies have no cmdline."""
    mark = (str(BIN) + "/").encode()
    out = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit() and int(d.name) != os.getpid():
            try:
                if mark in (d / "cmdline").read_bytes():
                    out.append(int(d.name))
            except OSError:
                pass
    return out


@pytest.fixture(autouse=True, scope="module")
def _no_leaks():
    """After this file's tests: end anything still running from the temporary home (so a failed run doesn't leave
    orphans either), remove the home, and fail if something had been left running."""
    yield
    left = _procs_from_home()
    for pid in left:
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except OSError:
            pass
    for _ in range(50):
        if not _procs_from_home():
            break
        time.sleep(0.1)
    for pid in _procs_from_home():
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    shutil.rmtree(HOME, ignore_errors=True)
    assert not left, f"processes left running after the snapshot test (now ended): {left}"
    assert not HOME.exists(), f"temporary home not removed: {HOME}"


def _rec(t: str, ts: str, cwd: str, **kw) -> dict:
    return {"type": t, "timestamp": ts, "cwd": cwd, **kw}


def _seed() -> None:
    projects = HOME / "Projects"
    for repo in ("alpha", "beta"):
        (projects / repo / ".git").mkdir(parents=True)
    (projects / "notes").mkdir()
    alpha, beta = str(projects / "alpha"), str(projects / "beta")
    pdir = HOME / ".claude/projects"
    a = pdir / "-alpha" / f"{SID_A}.jsonl"
    b = pdir / "-beta" / f"{SID_B}.jsonl"
    a.parent.mkdir(parents=True)
    b.parent.mkdir(parents=True)
    recs_a = [
        _rec("api-request-shape", "2026-12-10T01:00:00.000Z", alpha,
             shape={"tools": [{"name": "Bash"}, {"name": "Read"}, {"name": "mcp__github__get_issue"}]}),
        _rec("attachment", "2026-12-10T01:00:01.000Z", alpha, attachment={
            "type": "deferred_tools_delta", "addedNames": ["mcp__slack__post", "mcp__slack__read", "WebSearch"],
            "failedMcpServers": [{"name": "broken", "errorCode": "ENOENT"}], "pendingMcpServers": ["slow"]}),
        _rec("user", "2026-12-10T01:00:02.000Z", alpha, entrypoint="cli",
             message={"role": "user", "content": "Fix the failing test in alpha"}),
        _rec("assistant", "2026-12-10T01:00:03.000Z", alpha, message={"role": "assistant", "content": [
            {"type": "text", "text": "Looking at the test."},
            {"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q", "description": "Run tests"}}]}),
        _rec("user", "2026-12-10T01:00:04.000Z", alpha, message={"role": "user", "content": [
            {"type": "tool_result", "content": [{"type": "text", "text": "1 failed"}]}]}),
        _rec("assistant", "2026-12-10T01:00:05.000Z", alpha, message={"role": "assistant", "content": [
            {"type": "text", "text": "Fixed: the fixture path was wrong."}]}),
        _rec("system", "2026-12-10T01:00:06.000Z", alpha, subtype="turn_duration", durationMs=4000),
        _rec("ai-title", "2026-12-10T01:00:06.500Z", alpha, aiTitle="Fix alpha test"),
        _rec("user", "2026-12-10T01:01:00.000Z", alpha, origin={"kind": "peer", "name": "other", "body": "Status?"},
             message={"role": "user", "content": "<cross-session-message>Status?</cross-session-message>"}),
        _rec("assistant", "2026-12-10T01:01:01.000Z", alpha, message={"role": "assistant", "content": [
            {"type": "text", "text": "All green now."}]}),
        _rec("system", "2026-12-10T01:01:02.000Z", alpha, subtype="turn_duration", durationMs=900),
    ]
    recs_b = [
        _rec("user", "2026-12-09T08:00:00.000Z", beta, entrypoint="sdk-cli",
             message={"role": "user", "content": "Summarize beta's README"}),
        _rec("assistant", "2026-12-09T08:00:05.000Z", beta, message={"role": "assistant", "content": [
            {"type": "text", "text": "Beta is a small CLI."}]}),
        _rec("system", "2026-12-09T08:00:06.000Z", beta, subtype="turn_duration", durationMs=5000),
    ]
    a.write_text("".join(json.dumps(r) + "\n" for r in recs_a))
    b.write_text("".join(json.dumps(r) + "\n" for r in recs_b))
    now = time.time()
    os.utime(a, (now - 3600, now - 3600))
    os.utime(b, (now - 7200, now - 7200))


# ── normalization ─────────────────────────────────────────────────────────────────────────────────────────────────
_VOLATILE = {"pid", "interactive_claude_procs", "unregistered_claude_procs", "elapsed_s", "elapsed_ms", "since_instruction_s", "confirm_ms", "exit_ms", "loaded_at",
             "loaded_commit", "current_commit", "loaded_file_sha256", "current_file_sha256",
             # self_check.server: versions of what runs the tests (differ between the mcp 1.x and 2.x runs)
             "fleetdeck_version", "mcp_version", "mcp_major", "mcp_compat", "python"}
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_TIME_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?(\.\d+)?(Z|[+-]\d\d:\d\d)?")
_TASK_RE = re.compile(r"\b\d{4}-\d{6}-[0-9a-f]{6}\b")


class _Norm:
    def __init__(self) -> None:
        self.uuids: dict[str, str] = {SID_A: "<sid-A>", SID_B: "<sid-B>", SID_BG: "<sid-background>"}
        self.tasks: dict[str, str] = {}

    def s(self, t: str) -> str:
        t = t.replace(str(HOME), "<HOME>")
        t = t.replace(str(Path(sys.executable).parent), "<PYTHON_BIN>")  # where fleetdeck-grant-hook is installed
        t = _UUID_RE.sub(lambda m: self.uuids.setdefault(m.group(0), f"<uuid-{len(self.uuids) - 2}>"), t)
        t = _TASK_RE.sub(lambda m: self.tasks.setdefault(m.group(0), f"<task-{len(self.tasks) + 1}>"), t)
        return _TIME_RE.sub("<time>", t)

    def v(self, v, key: str | None = None):
        if key in _VOLATILE and (v is not None or key.endswith("_commit")):  # no git checkout → commit is null
            return "<volatile>"
        if isinstance(v, dict):
            return {self.s(k): self.v(x, k) for k, x in v.items()}
        if isinstance(v, list):
            return [self.v(x) for x in v]
        if isinstance(v, str):
            return self.s(v)
        return v


def _f(obj, snake: str, camel: str):
    """A protocol-type field under its mcp 2.x (snake_case) or 1.x (camelCase) name."""
    return getattr(obj, snake) if hasattr(obj, snake) else getattr(obj, camel)


def _result(norm: _Norm, r: types.CallToolResult):
    content = []
    for c in r.content:
        try:
            content.append(json.loads(c.text))
        except (AttributeError, json.JSONDecodeError):
            content.append(getattr(c, "text", repr(c)))
    return {"isError": _f(r, "is_error", "isError"), "content": norm.v(content),
            "structured": norm.v(_f(r, "structured_content", "structuredContent"))}


# ── the session ───────────────────────────────────────────────────────────────────────────────────────────────────
async def _session() -> dict:
    norm = _Norm()
    out: dict = {}
    window_to_pick = {"name": None}

    async def on_elicit(ctx, params: types.ElicitRequestParams):
        props = _f(params, "requested_schema", "requestedSchema").get("properties", {})
        if "window" in props:
            label = next(x for x in props["window"]["enum"] if x.startswith(window_to_pick["name"]))
            return types.ElicitResult(action="accept", content={"window": label})
        return types.ElicitResult(action="accept", content={"close": True})

    async with create_connected_server_and_client_session(fleetdeck_mcp.mcp, elicitation_callback=on_elicit) as c:
        async def call(label: str, tool: str, **args):
            r = await c.call_tool(tool, args)
            out[label] = {"tool": tool, "args": norm.v(args), **_result(norm, r)}
            return r

        def data(r: types.CallToolResult):
            sc = _f(r, "structured_content", "structuredContent")
            return sc if sc is not None else json.loads(r.content[0].text)

        tools = await c.list_tools()
        out["tools/list"] = [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools.tools]  # wire names

        await call("run_task", "run_task", prompt="Say hello", cwd=str(HOME / "Projects/alpha"), wait_seconds=20)
        slow = data(await call("run_task (slow)", "run_task", prompt="SLOW job", wait_seconds=0))
        await call("deck_status (task running)", "deck_status")
        await call("cancel_task", "cancel_task", task_id=slow["task_id"])
        await call("get_task", "get_task", task_id=slow["task_id"])
        await call("list_tasks", "list_tasks")
        await call("run_task (refused cwd)", "run_task", prompt="x", cwd="/")
        await call("run_task (refused rule)", "run_task", prompt="x", allowed_tools=["Bash"])

        await call("list_cli_sessions", "list_cli_sessions")
        await call("read_cli_session", "read_cli_session", cli_session_id=SID_A, include_tool_output=True)
        await call("read_cli_session (prefix)", "read_cli_session", cli_session_id=SID_B[:8], last_n=1)
        await call("read_cli_session (unknown)", "read_cli_session", cli_session_id="deadbeef")
        await call("cli_session_tools", "cli_session_tools", cli_session_id=SID_A, include_tool_names=True)
        await call("suggest_window_setup", "suggest_window_setup", prompt="work on alpha tests")

        await call("open_cli_window (no cwd)", "open_cli_window", prompt="hi")
        opened = data(await call("open_cli_window", "open_cli_window", prompt="Check alpha lint\nthen report",
                                 cwd=str(HOME / "Projects/alpha"), name="snapshot window", wait_seconds=20,
                                 wait_reply_seconds=20))
        await call("list_cli_sessions (open_only)", "list_cli_sessions", open_only=True)
        window_to_pick["name"] = "snapshot window"
        await call("send_to_session", "send_to_session", message="Any lint errors left?", target=opened["session_id"],
                   wait_reply_seconds=20)
        await call("get_reply", "get_reply", cli_session_id=opened["session_id"], wait_seconds=10)
        await call("deck_status", "deck_status", include_recent_closed=2)
        bg = next(o for o in data(await c.call_tool("list_cli_sessions", {"open_only": True}))["result"]
                  if o["session_id"] == SID_BG)
        await call("close_cli_window (not opened by fleetdeck)", "close_cli_window", target=SID_BG,
                   target_label=bg["target_label"])
        await call("close_cli_window", "close_cli_window", target=opened["session_id"], target_label=opened["target_label"])
        await call("deck_status (after close)", "deck_status", cwd_contains="alpha", include_recent_closed=1)
        await call("self_check", "self_check")
    return out


def _render(out: dict) -> str:
    return json.dumps(out, ensure_ascii=False, indent=1) + "\n"


def _untitled(schema):
    """A JSON schema without the titles pydantic derives from names ("Cwd", "run_taskArguments", ...). mcp 2.x leaves
    them out of tool input/output schemas (UntitledJsonSchema in mcp.server.mcpserver.utilities.func_metadata;
    fleetdeck sets no explicit titles); everything else in the tool list is the same."""
    if isinstance(schema, dict):
        return {k: _untitled(v) for k, v in schema.items() if not (k == "title" and isinstance(v, str))}
    if isinstance(schema, list):
        return [_untitled(x) for x in schema]
    return schema


def _expected(recorded: str) -> str:
    """The snapshot is recorded on mcp 1.x. On 2.x the tool results must match it byte for byte; the tool list must
    match it with the derived schema titles removed, and nothing else."""
    if not MCP2:
        return recorded
    out = json.loads(recorded)
    for t in out["tools/list"]:
        for key in ("inputSchema", "outputSchema"):
            if key in t:
                t[key] = _untitled(t[key])
    return _render(out)


def test_tools_snapshot():
    _seed()
    env = {**os.environ}
    bg = subprocess.Popen([str(TERM), str(FAKE), "--session-id", SID_BG, "--name", "background window", "--", "background job"],
                          cwd=HOME / "Projects/beta", env=env, stdin=subprocess.DEVNULL,
                          start_new_session=True)  # its own process group: the fake claude is the terminal's child
    try:
        regdir = HOME / ".claude/sessions"
        for _ in range(100):
            if any(SID_BG in f.read_text() for f in regdir.glob("*.json")):
                break
            time.sleep(0.05)
        else:
            raise AssertionError("the fake background window didn't register")
        got = _render(asyncio.run(_session()))
    finally:
        try:
            os.killpg(bg.pid, signal.SIGTERM)  # the fake terminal and the fake claude under it
        except ProcessLookupError:
            pass
        bg.wait(10)
        for _ in range(50):  # the fake claude exits on SIGTERM; wait until nothing from the home is left
            if not _procs_from_home():
                break
            time.sleep(0.1)
    if UPDATE or not SNAPSHOT.exists():
        assert not MCP2, "record the snapshot on mcp 1.x (the 2.x comparison is derived from it, see _expected)"
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(got)
    want = _expected(SNAPSHOT.read_text())
    if got != want:
        (SNAPSHOT.parent / "tools.actual.json").write_text(got)
    assert got == want, f"tool results differ from {SNAPSHOT.name}; see snapshots/tools.actual.json (diff the two files)"
