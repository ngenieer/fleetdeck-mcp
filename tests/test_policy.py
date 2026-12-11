"""Security policy tests: working-folder roots and allowed_tools limits.

    .venv/bin/python tests/test_policy.py

Never starts claude: run_task's process launch is replaced by a stub.
"""
import os
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ccm-policy-")).resolve()
HOME = TMP / "home"
OUTSIDE = TMP / "outside"
for d in (HOME / "Projects/app/src", OUTSIDE / "secret", TMP / "state", TMP / "projects", TMP / "reg"):
    d.mkdir(parents=True)
(HOME / "Projects/escape").symlink_to(OUTSIDE)            # symlink inside home → outside
(HOME / "Projects/inside-link").symlink_to(HOME / "Projects/app")  # symlink that stays inside

os.environ.update(
    HOME=str(HOME),
    FLEETDECK_CWD=str(HOME / "Projects"),
    FLEETDECK_STATE=str(TMP / "state"),
    FLEETDECK_PROJECTS_DIR=str(TMP / "projects"),
    FLEETDECK_REGISTRY_DIR=str(TMP / "reg"),
    FLEETDECK_NO_FALLBACK="1",
)
for k in ("FLEETDECK_ALLOWED_ROOTS", "FLEETDECK_ALLOW_UNRESTRICTED_BASH", "FLEETDECK_ALLOW_BROAD_WRITE"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fleetdeck import policy, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run

# run_task must not launch anything: record what it would start.
started: list[tuple] = []
claude._start = lambda prompt, cwd, *a, **k: started.append((cwd, a)) or "stub-task"
claude._wait = lambda task_id, wait_seconds: {"task_id": task_id, "status": "running"}



def check(label, cond):
    assert cond, label


def refused(fn, *args, must_contain=(), **kw):
    try:
        fn(*args, **kw)
    except ValueError as e:
        return all(s in str(e) for s in must_contain)
    return False


def allowed(fn, *args, **kw):
    try:
        fn(*args, **kw)
        return True
    except ValueError as e:
        print("     unexpected refusal:", str(e).splitlines()[0])
        return False


# --- working folder: default root = home ---------------------------------------------------------
def test_working_folder_default_root_home():
    check("default roots are the home folder", policy._allowed_roots() == [HOME])
    check("a folder under ~/Projects is allowed", allowed(policy._check_cwd, str(HOME / "Projects/app")))
    check("'~' paths are expanded", policy._check_cwd("~/Projects/app") == HOME / "Projects/app")
    check("no cwd falls back to FLEETDECK_CWD", policy._check_cwd(None) == HOME / "Projects")
    check("home itself is allowed", allowed(policy._check_cwd, str(HOME)))
    check("a folder outside home is refused, naming the env var",
          refused(policy._check_cwd, str(OUTSIDE), must_contain=("outside the allowed roots", "FLEETDECK_ALLOWED_ROOTS")))
    check("'/' is refused", refused(policy._check_cwd, "/"))
    check("a symlink escaping home is refused",
          refused(policy._check_cwd, str(HOME / "Projects/escape"), must_contain=("symlink",)))
    check("a path under an escaping symlink is refused", refused(policy._check_cwd, str(HOME / "Projects/escape/secret")))
    check("'..' escaping home is refused", refused(policy._check_cwd, str(HOME / "Projects/../../outside")))
    check("'..' that stays inside home is allowed", allowed(policy._check_cwd, str(HOME / "Projects/app/src/../..")))
    check("a symlink that stays inside home is allowed and resolved",
          policy._check_cwd(str(HOME / "Projects/inside-link")) == HOME / "Projects/app")
    check("a missing folder is refused", refused(policy._check_cwd, str(HOME / "nope"), must_contain=("does not exist",)))
    check("a home folder prefix trick (/x/home-evil) is refused",
          (TMP / "home-evil").mkdir() or refused(policy._check_cwd, str(TMP / "home-evil")))


# --- working folder: FLEETDECK_ALLOWED_ROOTS ---------------------------------------------------
def test_working_folder_claude_cli_mcp_allowed_roots():
    os.environ["FLEETDECK_ALLOWED_ROOTS"] = os.pathsep.join([str(HOME / "Projects/app"), str(OUTSIDE)])
    check("configured roots are used", policy._allowed_roots() == [HOME / "Projects/app", OUTSIDE])
    check("a folder in the second root is allowed", allowed(policy._check_cwd, str(OUTSIDE / "secret")))
    check("home is no longer allowed once roots are set", refused(policy._check_cwd, str(HOME)))
    check("the symlink into an allowed root is now allowed", allowed(policy._check_cwd, str(HOME / "Projects/escape")))
    os.environ["FLEETDECK_ALLOWED_ROOTS"] = f" {os.pathsep} "
    check("an empty roots setting falls back to home", policy._allowed_roots() == [HOME])
    del os.environ["FLEETDECK_ALLOWED_ROOTS"]


# --- run_task and open_cli_window use the same check -------------------------------------------------
def test_run_task_and_open_cli_window_use_the_same_check():
    check("run_task refuses a cwd outside home before starting anything",
          refused(tools.run_task, "hi", cwd=str(OUTSIDE)) and not started)
    check("run_task refuses an escaping symlink", refused(tools.run_task, "hi", cwd=str(HOME / "Projects/escape")))
    check("ordinary run_task (no cwd) still starts in ~/Projects",
          allowed(tools.run_task, "hi") and started[-1][0] == str(HOME / "Projects"))
    check("ordinary run_task with cwd and narrow tools starts with the resolved folder",
          allowed(tools.run_task, "hi", cwd="~/Projects/app", allowed_tools=["Bash(git log:*)", "Edit"])
          and started[-1][0] == str(HOME / "Projects/app"))
    check("open_cli_window refuses a cwd outside home",
          refused(tools.open_cli_window, "hi", cwd=str(OUTSIDE), must_contain=("outside the allowed roots",)))


# --- allowed_tools ------------------------------------------------------------------------------------
def test_allowed_tools():
    OK_RULES = [
        ["Bash(git log:*)", "Edit"], ["Read", "Grep", "Glob"], ["Bash(npm test)"], ["Bash(npm run *)"],
        ["Bash(python -m pytest:*)"], ["Bash(bash scripts/build.sh)"], ["Bash(sudo apt list)"],
        ["Edit(src/**)"], ["Write(docs/*.md)"], ["WebFetch(domain:example.com)"], ["mcp__github__get_issue"],
    ]
    BASH_BAD = [
        "Bash", "bash", "Bash(*)", "Bash(**)", "Bash(:*)", "Bash()", "Bash( )", "Bash(* --help)",
        "Bash(sh:*)", "Bash(bash -c:*)", "Bash(/bin/bash:*)", "Bash(python:*)", "Bash(python3 -c:*)", "Bash(node -e *)",
        "Bash(sudo:*)", "Bash(sudo -u root:*)", "Bash(env FOO=1:*)", "Bash(xargs *)", "Bash(timeout 10 *)", "Bash(eval *)",
        "*", "B*",
    ]
    WRITE_BAD = ["Edit(//**)", "Edit(/**)", "Write(~/**)", "Edit(**)", "MultiEdit(//)", "NotebookEdit(~)"]

    for r in OK_RULES:
        check(f"allowed: {r}", allowed(policy._check_allowed_tools, r))
    for r in BASH_BAD:
        check(f"refused: {r}", refused(policy._check_allowed_tools, [r], must_contain=("FLEETDECK_ALLOW_UNRESTRICTED_BASH=1",)))
    for r in WRITE_BAD:
        check(f"refused: {r}", refused(policy._check_allowed_tools, [r], must_contain=("FLEETDECK_ALLOW_BROAD_WRITE=1",)))
    check("rules hidden in a comma/space-separated item are found",
          refused(policy._check_allowed_tools, ["Read,Bash"]) and refused(policy._check_allowed_tools, ["Read Bash(*)"]))
    check("parentheses with spaces are not split", allowed(policy._check_allowed_tools, ["Bash(git log --oneline:*)"]))
    check("a garbled rule is refused", refused(policy._check_allowed_tools, ["Bash(git"], must_contain=("not a recognizable",)))
    check("the error lists every refused rule",
          refused(policy._check_allowed_tools, ["Bash", "Edit(//**)", "Read"], must_contain=("'Bash'", "'Edit(//**)'")))
    check("run_task refuses unrestricted Bash before starting anything",
          (n := len(started)) is not None and refused(tools.run_task, "hi", allowed_tools=["Bash"]) and len(started) == n)

    os.environ["FLEETDECK_ALLOW_UNRESTRICTED_BASH"] = "1"
    check("FLEETDECK_ALLOW_UNRESTRICTED_BASH=1 allows unrestricted Bash",
          all(allowed(policy._check_allowed_tools, [r]) for r in BASH_BAD))
    check("... but not broad writes", refused(policy._check_allowed_tools, ["Edit(//**)"]))
    os.environ["FLEETDECK_ALLOW_UNRESTRICTED_BASH"] = "true"
    check("only the value 1 lifts the restriction", refused(policy._check_allowed_tools, ["Bash"]))
    del os.environ["FLEETDECK_ALLOW_UNRESTRICTED_BASH"]
    os.environ["FLEETDECK_ALLOW_BROAD_WRITE"] = "1"
    check("FLEETDECK_ALLOW_BROAD_WRITE=1 allows broad writes",
          all(allowed(policy._check_allowed_tools, [r]) for r in WRITE_BAD))
    check("... but not unrestricted Bash", refused(policy._check_allowed_tools, ["Bash"]))
    del os.environ["FLEETDECK_ALLOW_BROAD_WRITE"]


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
