"""One-time grants (docs/grant-action.md): reading `git push` commands, the decision table, grant records (atomic
write, one use under races, expiry, replacement, deletion), the fleetdeck-grant-hook program, grant profiles and the
grant_action tool. Uses real git with local bare repositories in a temporary folder — nothing leaves the machine and
no window is opened.

    uv run pytest tests/test_grants.py
"""
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-grants-")).resolve()
STATE = TMP / "state"
PROFILES = TMP / "profiles"
os.environ.update(FLEETDECK_STATE=str(STATE), FLEETDECK_PROJECTS_DIR=str(TMP / "p"), FLEETDECK_REGISTRY_DIR=str(TMP / "r"),
                  FLEETDECK_NO_FALLBACK="1", FLEETDECK_SETTINGS_PROFILES=str(PROFILES), FLEETDECK_ALLOWED_ROOTS=str(TMP))
for k in ("FLEETDECK_GRANT_CONFIRM", "FLEETDECK_ALLOW_UNRESTRICTED_BASH", "FLEETDECK_ALLOW_BROAD_WRITE"):
    os.environ.pop(k, None)
REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fleetdeck import grants, policy, state, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run
SID = "11111111-1111-4111-8111-111111111111"
SID2 = "22222222-2222-4222-8222-222222222222"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env={**os.environ, **GIT_ENV})


@pytest.fixture(scope="module", autouse=True)
def repos():
    """work/ (a clone) with remotes origin → origin.git and other → other.git, plus an unrelated repo elsewhere/."""
    for name in ("origin.git", "other.git"):
        git("init", "-q", "--bare", "-b", "main", str(TMP / name), cwd=TMP)
    git("init", "-q", "-b", "main", str(TMP / "work"), cwd=TMP)
    git("remote", "add", "origin", str(TMP / "origin.git"), cwd=TMP / "work")
    git("remote", "add", "other", str(TMP / "other.git"), cwd=TMP / "work")
    git("commit", "-q", "--allow-empty", "-m", "x", cwd=TMP / "work")
    git("config", "alias.pf", "push --force", cwd=TMP / "work")
    (TMP / "work/sub").mkdir()
    git("init", "-q", "-b", "main", str(TMP / "elsewhere"), cwd=TMP)
    git("remote", "add", "origin", str(TMP / "origin.git"), cwd=TMP / "elsewhere")
    os.environ.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    yield


@pytest.fixture(autouse=True)
def clean_state():
    shutil.rmtree(STATE, ignore_errors=True)
    STATE.mkdir(parents=True)
    yield


WORK = str(TMP / "work")


def _grant(sid=SID, remote="origin", branch="main", repo=None, url=None, now=None):
    rec = grants.new_record(session_id=sid, window_pid=1, window_proc_start="1", repo=repo or WORK, remote=remote,
                            remote_url=url or str(TMP / f"{remote}.git"), branch=branch, approved_via="test", now=now)
    grants.write_grant(STATE, rec)
    return rec


# --- reading commands ------------------------------------------------------------------------------------------------
DENY = [
    "git push --force origin main", "git push -f origin main", "git push origin main --force", "git push origin main -f",
    "git push --force-with-lease origin main", "git push --force-with-lease=main:abc origin main",
    "git push --force-if-includes origin main", "git push origin +main", "git push origin main:+main",
    "git push -uf origin main", "git push --forc origin main", "git push --mirror origin", "git push --prune origin main",
    "git push --delete origin old", "git push -d origin old", "git push origin :old", "git push --del origin old",
    "git -C . push -f origin main", "git -c x=y push --force origin main", "cd x && git push -f origin main",
    "sh -c \"git push --force origin main\"", "git 'push' -f origin main", "git pu\\sh --force origin main",
    "/usr/bin/git push -f origin main", "echo ok; git push origin main --force", "eval 'git push -f origin main'",
]
SIMPLE = [
    ("git push origin main", "origin", "main"), ("git push -u origin feature-x", "origin", "feature-x"),
    ("git push --set-upstream origin a/b", "origin", "a/b"), ("git push -q origin main", "origin", "main"),
    ("git push origin refs/heads/main", "origin", "main"), ("git push origin main:main", "origin", "main"),
    ("git push 'origin' \"main\"", "origin", "main"), ("git push --porcelain -v other main", "other", "main"),
]
OTHER_PUSH = [
    "git push", "git push origin", "git push origin main other", "git -C . push origin main", "git -c a=b push origin main",
    "git push origin HEAD", "git push origin main:other", "git push origin main && echo ok", "git push origin $BRANCH",
    "git push origin $(git branch --show-current)", "(git push origin main)", "git push origin main # c",
    "env A=1 git push origin main", "GIT_DIR=x git push origin main", "git push --tags origin", "git push --all origin",
    "git push -n origin main", "git push origin main -u", "git push origin ma*", "sudo git push origin main",
    "git push origin ../main", "git push origin -main", "git push origin main\ngit push other main",
]
NONE = ["git status", "git commit -m 'push -f fix'", "ls -la", "pushd x", "npm run push", "git log --format=push"]


@pytest.mark.parametrize("cmd", DENY)
def test_force_delete_mirror_prune_are_denied(cmd):
    assert grants.classify(cmd)[0] == "deny"


@pytest.mark.parametrize("cmd, remote, branch", SIMPLE)
def test_simple_push_form(cmd, remote, branch):
    assert grants.classify(cmd) == ("push", {"remote": remote, "branch": branch})


@pytest.mark.parametrize("cmd", OTHER_PUSH)
def test_other_push_forms_are_not_simple(cmd):
    kind, why = grants.classify(cmd)
    assert kind == "push_other" and why


@pytest.mark.parametrize("cmd", NONE)
def test_non_push_commands_get_no_decision(cmd):
    assert grants.classify(cmd, aliases=lambda: {"pf"}) == ("none", None)


def test_git_push_words_anywhere_are_asked_conservatively():
    # the rough reading finds `git … push` inside other commands too (sh -c "…", echo …); that only ever asks
    assert grants.classify("echo git push origin main")[0] == "push_other"


def test_aliases_are_asked():
    assert grants.classify("git pf origin main", aliases=lambda: {"pf"})[0] == "alias"
    assert grants.classify("git pf origin main", aliases=lambda: set())[0] == "none"
    assert grants.git_aliases(WORK) >= {"pf"}


@pytest.mark.parametrize("name, ok", [("main", True), ("feature/x-1", True), ("a.b", True), ("-x", False), ("HEAD", False),
                                      ("a..b", False), ("a b", False), ("a:b", False), ("a~1", False), ("x.lock", False),
                                      ("a//b", False), ("", False), ("@", False), ("a@{1}", False), ("/a", False)])
def test_branch_names(name, ok):
    assert grants.valid_branch(name) is ok


@pytest.mark.parametrize("name, ok", [("origin", True), ("up-stream_2.x", True), ("-o", False), ("a b", False), ("a/b", False), ("", False)])
def test_remote_names(name, ok):
    assert grants.valid_remote(name) is ok


def test_redact_url():
    assert grants.redact_url("https://user:tok@github.com/u/r.git") == "https://github.com/u/r.git"
    assert grants.redact_url("git@github.com:u/r.git") == "git@github.com:u/r.git"
    assert grants.redact_url("/srv/r.git") == "/srv/r.git"


# --- records ------------------------------------------------------------------------------------------------------
def test_record_files_are_private_and_hold_no_url():
    rec = _grant(url="https://user:secret-token@example.invalid/r.git")
    f = grants.grants_dir(STATE) / SID / f"{rec['grant_id']}.json"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert stat.S_IMODE(f.parent.stat().st_mode) == 0o700 and stat.S_IMODE(f.parent.parent.stat().st_mode) == 0o700
    assert "secret-token" not in f.read_text() and "example.invalid" not in f.read_text(), "only a digest of the URL is kept"
    assert not list(f.parent.glob("*.tmp"))


def test_new_grant_replaces_the_previous_one():
    a = _grant(branch="a")
    b = _grant(branch="b")
    live = grants.live_grants(STATE, SID)
    assert [r["grant_id"] for r in live] == [b["grant_id"]] and a["grant_id"] != b["grant_id"]


def test_expiry_and_sweep():
    old = _grant(now=time.time() - grants.GRANT_TTL - 1)
    assert grants.live_grants(STATE, SID) == []
    assert grants.claim(STATE, SID, lambda r: True) is None, "an expired grant can't be used"
    assert grants.sweep(STATE) == 1 and not (grants.grants_dir(STATE) / SID).exists()
    assert old["expires_at"] - old["created_at"] == 600


def test_delete_session_on_close():
    _grant()
    _grant(sid=SID2)
    assert grants.delete_session(STATE, SID) == 1
    assert grants.live_grants(STATE, SID) == [] and len(grants.live_grants(STATE, SID2)) == 1
    assert grants.delete_session(STATE, "not-a-session") == 0


def test_claim_is_one_use_under_races():
    rec = _grant()
    wins, barrier = [], threading.Barrier(16)

    def worker():
        barrier.wait()
        r = grants.claim(STATE, SID, lambda r: True)
        if r:
            wins.append(r["grant_id"])
    threads = [threading.Thread(target=worker) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert wins == [rec["grant_id"]], "exactly one of 16 concurrent claims gets the grant"
    assert not list((grants.grants_dir(STATE) / SID).iterdir()), "the used grant and its claim file are gone"


def test_claim_only_reads_its_own_window():
    _grant(sid=SID2)
    assert grants.claim(STATE, SID, lambda r: True) is None
    assert grants.claim(STATE, "../" + SID2, lambda r: True) is None


# --- decision table (real git) ---------------------------------------------------------------------------------------
def test_grant_allows_once_then_asks():
    rec = _grant()
    d = grants.decide(STATE, SID, WORK, "git push origin main")
    assert d["decision"] == "allow" and d["grant_id"] == rec["grant_id"]
    d2 = grants.decide(STATE, SID, WORK, "git push origin main")
    assert d2["decision"] == "ask" and "no live grant" in d2["reason"]


def test_force_is_denied_even_with_a_grant():
    _grant()
    assert grants.decide(STATE, SID, WORK, "git push --force origin main")["decision"] == "deny"
    assert len(grants.live_grants(STATE, SID)) == 1, "a denied command doesn't use up the grant"


@pytest.mark.parametrize("cmd, cwd, why", [
    ("git push other main", WORK, "another repository, remote"),
    ("git push origin dev", WORK, "another repository, remote"),
    ("git push origin main", str(TMP / "elsewhere"), "another repository"),
    ("git push nosuch main", WORK, "not found"),
    ("git push origin main", str(TMP), "not inside a git repository"),
])
def test_mismatches_are_asked_and_keep_the_grant(cmd, cwd, why):
    _grant()
    d = grants.decide(STATE, SID, cwd, cmd)
    assert d["decision"] == "ask" and why in d["reason"]
    assert len(grants.live_grants(STATE, SID)) == 1


def test_subfolder_of_the_repo_matches():
    _grant()
    assert grants.decide(STATE, SID, str(TMP / "work/sub"), "git push origin main")["decision"] == "allow"


def test_repointed_remote_is_asked():
    _grant()
    git("remote", "set-url", "--push", "origin", str(TMP / "other.git"), cwd=WORK)
    try:
        assert grants.decide(STATE, SID, WORK, "git push origin main")["decision"] == "ask"
    finally:
        git("remote", "set-url", "--delete", "--push", "origin", str(TMP / "other.git"), cwd=WORK)


def test_other_window_and_missing_session_are_asked():
    _grant(sid=SID2)
    assert grants.decide(STATE, SID, WORK, "git push origin main")["decision"] == "ask"
    assert grants.decide(STATE, None, WORK, "git push origin main")["decision"] == "ask"


@pytest.mark.parametrize("cmd", ["git -C . push origin main", "git push", "echo x; git push origin main",
                                 "git push origin main && echo done", "cd . && cd . && git push origin main",
                                 "cd /tmp || git push origin main", "git push origin main | cat"])
def test_other_push_forms_are_denied_with_the_exact_form_while_a_grant_is_live(cmd):
    _grant()
    d = grants.decide(STATE, SID, WORK, cmd)
    assert d["decision"] == "deny", d
    assert "exactly `git push origin main`" in d["reason"] and "nothing before or after" in d["reason"]
    assert "not the owner refusing" in d["reason"]
    assert len(grants.live_grants(STATE, SID)) == 1, "a denied form doesn't use up the grant"
    assert grants.decide(STATE, SID, WORK, "git push origin main")["decision"] == "allow", "the exact retry works"


def test_without_a_live_grant_other_forms_are_still_asked():
    assert grants.decide(STATE, SID, WORK, "git -C . push origin main")["decision"] == "ask"
    assert grants.decide(STATE, SID, WORK, "cd . && git push origin main")["decision"] == "ask"
    _grant(sid=SID2)
    assert grants.decide(STATE, SID, WORK, "git push origin main | cat")["decision"] == "ask", "another window's grant"


def test_alias_and_non_push_are_unchanged_with_a_grant():
    _grant()
    assert grants.decide(STATE, SID, WORK, "git pf origin main")["decision"] == "ask", "alias"
    assert grants.decide(STATE, SID, WORK, "ls") is None
    assert grants.decide(STATE, SID, WORK, "cd . && git push -f origin main")["decision"] == "deny"
    assert "Never allowed" in grants.decide(STATE, SID, WORK, "echo; git push --mirror origin")["reason"]


# `cd <dir> && git push <remote> <branch>`: allowed only into the granted repository's own folder
@pytest.mark.parametrize("cmd, want", [
    ("cd {work} && git push origin main", ("push", "{work}")),
    ("cd '{work}' && git push -u origin main", ("push", "{work}")),
    ("cd ~/w && git push origin main", ("push", "~/w")),
    ("cd ../work && git push origin main", ("push", "../work")),
    ("  cd {work}  &&  git push origin main ", ("push", "{work}")),
    ("cd {work} && git push origin main && echo", "push_other"),
    ("cd {work}; git push origin main", "push_other"),
    ("cd {work} || git push origin main", "push_other"),
    ("cd - && git push origin main", "push_other"),
    ("cd ~other && git push origin main", "push_other"),
    ("cd $HOME && git push origin main", "push_other"),
    ("cd {work} && git push origin", "push_other"),
    ("cd && git push origin main", "push_other"),
    ("cd {work} && cd {work} && git push origin main", "push_other"),
    ("cd {work} && git push --force origin main", "deny"),
])
def test_cd_push_reading(cmd, want):
    kind, info = grants.classify(cmd.format(work=WORK))
    if isinstance(want, tuple):
        assert kind == want[0] and info == {"remote": "origin", "branch": "main", "cd": want[1].format(work=WORK)}
    else:
        assert kind == want


def test_cd_target_normalizes(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    real = os.path.realpath(tmp_path / "real")
    assert grants.cd_target("~/link", None) == real
    assert grants.cd_target("~", None) == os.path.realpath(tmp_path)
    assert grants.cd_target("link", str(tmp_path)) == real
    assert grants.cd_target("./real/../link", str(tmp_path)) == real
    assert grants.cd_target("link", None) is None


@pytest.mark.parametrize("make_dir, decision", [
    (lambda: WORK, "allow"),
    (lambda: _link(TMP / "worklink", WORK), "allow"),
    (lambda: str(TMP / "work" / "sub"), "deny"),  # inside the repository, but not its folder exactly
    (lambda: str(TMP / "elsewhere"), "deny"),
    (lambda: str(TMP / "nosuchdir"), "deny"),
])
def test_cd_push_decision(make_dir, decision):
    _grant()
    d = grants.decide(STATE, SID, str(TMP), f"cd {make_dir()} && git push origin main")
    assert d["decision"] == decision, d
    if decision == "deny":
        assert "doesn't go to the granted repository's folder" in d["reason"] and len(grants.live_grants(STATE, SID)) == 1


def test_cd_push_relative_to_the_window_folder():
    _grant()
    assert grants.decide(STATE, SID, str(TMP / "work" / "sub"), "cd .. && git push origin main")["decision"] == "allow"


def _link(link, target):
    if not os.path.lexists(link):
        os.symlink(target, link)
    return str(link)


# --- the hook program ------------------------------------------------------------------------------------------------
def _hook(payload, argv=None):
    out = io.StringIO()
    rc = grants.hook_main(argv if argv is not None else ["--state", str(STATE)],
                          stdin=io.StringIO(payload if isinstance(payload, str) else json.dumps(payload)), stdout=out)
    return rc, (json.loads(out.getvalue()) if out.getvalue().strip() else None)


def _bash(cmd, sid=SID, cwd=WORK):
    return {"session_id": sid, "cwd": cwd, "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": cmd}}


def test_hook_outputs_decisions_and_logs_them():
    rec = _grant()
    rc, out = _hook(_bash("git push origin main"))
    assert rc == 0 and out["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert out["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    rc, out = _hook(_bash("git push --force origin main"))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    rc, out = _hook(_bash("git push origin main"))
    assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
    log = grants.read_log(STATE, SID)
    assert [e["decision"] for e in log] == ["allow", "deny", "ask"] and log[0]["grant_id"] == rec["grant_id"]
    assert stat.S_IMODE((grants.grants_dir(STATE) / "log.jsonl").stat().st_mode) == 0o600
    assert all("command" not in e for e in log), "the log keeps parsed fields, not the command text"


def test_hook_writes_allow_and_deny_to_the_audit_record():
    from fleetdeck import audit
    before = len(audit.recent(STATE, 1000))
    rec = _grant()
    _hook(_bash("git push origin main"))           # allow: the grant is used
    _hook(_bash("git push --force origin main"))   # deny
    _hook(_bash("git push origin main"))           # ask: no grant decision, not audited
    new = audit.recent(STATE, 1000)[before:]
    assert [e["event"] for e in new] == ["grant_used", "grant_denied"]
    assert new[0]["grant_id"] == rec["grant_id"] and new[0]["window"]["session_id"] == SID
    assert new[0]["target"] == {"remote": "origin", "branch": "main"} and new[0]["action"] == "git_push"
    text = audit.path(STATE).read_text()
    assert "--force" not in text and "fleetdeck:" not in text, "no command text or reason in the audit record"
    assert stat.S_IMODE(audit.path(STATE).stat().st_mode) == 0o600


def test_hook_ignores_other_tools_and_plain_commands():
    assert _hook({**_bash("git push -f origin main"), "tool_name": "Edit"}) == (0, None)
    assert _hook(_bash("ls")) == (0, None)
    assert grants.read_log(STATE) == []


def test_hook_fails_closed_on_bad_input():
    rc, out = _hook("not json")
    assert rc == 2 and out is None, "exit 2 blocks the call"


def test_hook_program_is_installed_and_runs():
    exe = Path(sys.executable).parent / grants.HOOK_PROGRAM
    if not exe.exists():
        pytest.skip("fleetdeck-grant-hook not installed in this environment (uv sync)")
    _grant()
    t0 = time.time()
    r = subprocess.run([str(exe), "--state", str(STATE)], input=json.dumps(_bash("git push origin main")),
                       capture_output=True, text=True, timeout=30)
    took = time.time() - t0
    assert r.returncode == 0 and json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert took < 5, f"hook took {took:.2f}s"


# --- grant profiles ----------------------------------------------------------------------------------------------
@pytest.fixture
def profiles():
    shutil.rmtree(PROFILES, ignore_errors=True)
    PROFILES.mkdir(mode=0o700)
    yield PROFILES


def _write_profile(name, data):
    p = PROFILES / f"{name}.json"
    p.write_text(json.dumps(data))
    p.chmod(0o600)


HOOK = {"type": "command", "command": "\"$HOME/x/.venv/bin/fleetdeck-grant-hook\" --state /s", "onFailure": "block"}


def test_example_grant_profile_is_accepted(profiles):
    shutil.copy(REPO_ROOT / "examples/settings-profiles/grant.json", PROFILES / "grant.json")
    (PROFILES / "grant.json").chmod(0o600)
    assert "fleetdeck" not in policy._load_settings_profile("grant")
    assert policy._grant_profile_refusal("grant") is None


@pytest.mark.parametrize("data, why", [
    ({"fleetdeck": {"grant_hook": True}}, "needs a PreToolUse hook for Bash that runs fleetdeck-grant-hook"),
    ({"fleetdeck": {"grant_hook": True}, "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [HOOK]}]}}, "needs a PreToolUse hook"),
    ({"fleetdeck": {"grant_hook": True}, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{**HOOK, "command": "/x/other-hook"}]}]}},
     "needs a PreToolUse hook"),
    ({"fleetdeck": {"grant_hook": True, "test_profile": True}, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [HOOK]}]}},
     "can't also be a test profile"),
    ({"fleetdeck": {"grant_hook": True}, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [HOOK]}]},
      "permissions": {"ask": ["Bash(git push:*)"]}}, "covers git push"),
    ({"fleetdeck": {"grant_hook": True}, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [HOOK]}]},
      "permissions": {"ask": ["Bash(git *)"]}}, "covers git push"),
    ({"fleetdeck": {"grant_hook": "yes"}}, "must be true or false"),
])
def test_bad_grant_profiles_are_refused(profiles, data, why):
    _write_profile("g", data)
    with pytest.raises(ValueError, match=why):
        policy._load_settings_profile("g")


def test_grant_profile_matcher_and_ask_rules_that_are_fine(profiles):
    data = {"fleetdeck": {"grant_hook": True}, "hooks": {"PreToolUse": [{"matcher": "Bash|Edit", "hooks": [HOOK]}]},
            "permissions": {"ask": ["Bash(git log:*)", "Edit"], "deny": ["Bash(git push --force*)"]}}
    _write_profile("g", data)
    assert policy._grant_profile_refusal("g") is None


def test_non_grant_profiles_are_refused_for_grants(profiles):
    _write_profile("plain", {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [HOOK]}]}})
    assert "isn't a grant profile" in policy._grant_profile_refusal("plain")
    assert "without a settings profile" in policy._grant_profile_refusal(None)
    assert "can't be used now" in policy._grant_profile_refusal("absent")


# --- grant_action tool ---------------------------------------------------------------------------------------------
@pytest.fixture
def window(monkeypatch, profiles):
    shutil.copy(REPO_ROOT / "examples/settings-profiles/grant.json", PROFILES / "grant.json")
    (PROFILES / "grant.json").chmod(0o600)
    opt = {"sid": SID, "window_name": "w", "window_cwd": WORK, "label": "w — xterm · work", "stable_label": "w — xterm · work"}
    rec = {"opened": {SID: {"prompt": "p", "at": "2026-12-14T00:00:00", "settings_profile": "grant"}}}
    monkeypatch.setattr(tools, "_window_options", lambda: [opt])
    monkeypatch.setattr(claude, "_session_id", lambda t: t)
    monkeypatch.setattr(claude, "_registry_entry", lambda sid: {"pid": 4242, "procStart": "99", "cwd": WORK} if sid == SID else None)
    monkeypatch.setattr(state, "_opened_load", lambda: rec["opened"])
    monkeypatch.setattr(state, "GRANT_CONFIRM", "client-approval")
    return rec


def _call(ctx=None, **kw):
    args = {"target": SID, "target_label": "w — xterm · work", "remote": "origin", "branch": "main", **kw}
    return anyio.run(lambda: tools.grant_action(ctx, **args))


def test_grant_action_writes_a_grant_the_hook_accepts(window):
    r = _call()
    assert r["granted"] and r["approved_via"] == "client-approval" and r["command"] == "git push origin main"
    assert r["repo"] == WORK.replace(str(Path.home()), "~", 1) and r["remote_url"] == str(TMP / "origin.git")
    assert "always ask" in r["requirement"] and "git push origin main" in r["approval"] and 590 <= r["expires_in_s"] <= 600
    live = grants.live_grants(STATE, SID)
    assert len(live) == 1 and live[0]["window_pid"] == 4242 and live[0]["approved_via"] == "client-approval"
    assert _hook(_bash("git push origin main"))[1]["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert [e["decision"] for e in grants.read_log(STATE, SID)] == ["granted", "allow"]


def test_grant_action_shows_in_deck_status_and_get_reply_events(window):
    r = _call()
    g = tools._deck_grant(SID)["grant"]
    assert g["live"]["grant_id"] == r["grant_id"] and g["recent_decisions"][0]["decision"] == "granted"
    grants.decide(STATE, SID, WORK, "git push origin main")
    tools.grants.log_event(STATE, {"session_id": SID, "decision": "allow", "grant_id": r["grant_id"]})
    assert tools._deck_grant(SID)["grant"]["live"] is None
    assert tools._grant_events(SID)[-1]["decision"] == "allow"
    assert tools._deck_grant(SID2) == {}


def test_second_grant_replaces_the_first(window):
    a = _call(branch="a")
    b = _call(branch="b")
    assert [g["grant_id"] for g in grants.live_grants(STATE, SID)] == [b["grant_id"]] != [a["grant_id"]]


@pytest.mark.parametrize("kw, why", [
    ({"remote": "-o"}, "remote must be"), ({"branch": "a..b"}, "not a valid branch name"), ({"action": "rm"}, "action must be"),
    ({"target_label": "wrong"}, "target_label doesn't match"), ({"target": SID2}, "Not an open window"),
    ({"remote": "nosuch"}, "isn't configured"),
])
def test_grant_action_argument_and_window_checks(window, kw, why):
    with pytest.raises(ValueError, match=why):
        _call(**kw)
    assert grants.live_grants(STATE, SID) == []


def test_grant_action_refuses_windows_without_a_grant_profile(window):
    window["opened"] = {}
    with pytest.raises(ValueError, match="wasn't opened by fleetdeck"):
        _call()
    window["opened"] = {SID: {"prompt": "p", "at": "x"}}
    with pytest.raises(ValueError, match="without a settings profile"):
        _call()


def _ctx(form: bool, accept: bool):
    async def elicit(message, schema):
        _ctx.asked.append(message)
        return SimpleNamespace(action="accept" if accept else "decline", data=SimpleNamespace(allow=accept))
    caps = SimpleNamespace(elicitation=SimpleNamespace(form={}, url=None) if form else None)
    return SimpleNamespace(session=SimpleNamespace(client_params=SimpleNamespace(capabilities=caps)), elicit=elicit)


_ctx.asked = []


def test_confirm_modes(window, monkeypatch):
    monkeypatch.setattr(state, "GRANT_CONFIRM", "elicitation")
    with pytest.raises(ValueError, match="can't show a confirmation form"):
        _call(_ctx(form=False, accept=True))
    r = _call(_ctx(form=True, accept=True))
    assert r["granted"] and r["approved_via"] == "elicitation" and "requirement" not in r
    assert "git push origin main" in _ctx.asked[-1] and "Window 'w'" in _ctx.asked[-1]
    grants.delete_session(STATE, SID)
    r = _call(_ctx(form=True, accept=False))
    assert r["granted"] is False and r["outcome"] == "declined_by_user" and grants.live_grants(STATE, SID) == []
    monkeypatch.setattr(state, "GRANT_CONFIRM", "auto")
    assert _call(_ctx(form=False, accept=True))["approved_via"] == "client-approval"
    assert _call(_ctx(form=True, accept=True))["approved_via"] == "elicitation"
    monkeypatch.setattr(state, "GRANT_CONFIRM", "bogus")
    with pytest.raises(ValueError, match="grant_action is off"):
        _call()


def test_grants_are_off_by_default(window, monkeypatch):
    env = {k: v for k, v in os.environ.items() if k != "FLEETDECK_GRANT_CONFIRM"}
    out = subprocess.run([sys.executable, "-c", "from fleetdeck import tools; print(tools.state.GRANT_CONFIRM, tools._grant_mode())"],
                         cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=True).stdout.strip()
    assert out == "default off"  # D3: no approval bot configured → off
    monkeypatch.setattr(state, "GRANT_CONFIRM", "default")
    r = _call()
    assert r["granted"] is False and r["outcome"] == "grants_off"
    monkeypatch.setattr(state, "GRANT_CONFIRM", "off")
    r = _call()
    assert r["granted"] is False and r["outcome"] == "grants_off" and "window's own permission prompt" in r["next_step"]
    assert grants.live_grants(STATE, SID) == [] and grants.read_log(STATE) == []
    g = tools._grants_report({"form_elicitation": True})
    assert g["effective_for_this_client"].startswith("off") and "can't detect" in g["warning"]


def test_out_of_band_without_a_bot_writes_nothing(window, monkeypatch):
    monkeypatch.setattr(state, "GRANT_CONFIRM", "out-of-band")
    r = _call()
    assert r["granted"] is False and r["outcome"] == "approval_unavailable" and grants.live_grants(STATE, SID) == []
    assert "window's own permission prompt" in r["next_step"]
    assert "neither the approval bot nor the desktop dialog" in tools._grants_report({})["effective_for_this_client"]


def test_client_approval_result_carries_the_warning(window):
    r = _call()
    assert "can't detect" in r["warning"] and "always ask" in r["requirement"]


def test_self_check_reports_grant_settings(window):
    g = tools._grants_report({"form_elicitation": False})
    assert g["confirm"]["value"] == "client-approval" and g["effective_for_this_client"] == "client-approval"
    assert "always ask" in g["requirement"]


def test_opened_record_keeps_the_settings_profile(monkeypatch, tmp_path):
    monkeypatch.setattr(state, "OPENED_FILE", tmp_path / "opened.json")
    state._opened_save(SID, "p", settings_profile="grant")
    state._opened_save(SID2, "p")
    d = json.loads((tmp_path / "opened.json").read_text())
    assert d[SID]["settings_profile"] == "grant" and "settings_profile" not in d[SID2]


def test_ids_are_uuid_shaped():
    rec = grants.new_record(session_id=SID, window_pid=None, window_proc_start=None, repo=WORK, remote="origin",
                            remote_url="u", branch="main", approved_via="t")
    assert uuid.UUID(hex=rec["grant_id"]) and rec["params"]["force"] is False


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


# --- grant_action through out-of-band approval (docs/oob-approval.md) ----------------------------------------------
from fakes.fake_telegram import CHAT, FakeAPI  # noqa: E402

from fleetdeck import approvals  # noqa: E402

BOT = {"token": "123456789:AAH" + "x" * 32, "chat_id": CHAT, "user_id": CHAT, "source": "test"}


@pytest.fixture
def phone(window, monkeypatch):
    """The approval bot 'configured' with a fake Telegram; auto=None until a test sets it."""
    api = FakeAPI(approvals.ChannelError)
    svc = approvals.ApprovalService(STATE, BOT, api=api, poll_timeout=0, sleep=lambda s: time.sleep(0.01),
                                    handlers={"grant": tools._approve_grant, "close_window": tools._approve_close})
    api.svc = svc
    monkeypatch.setattr(tools, "_approval_service", lambda: (svc, {"configured": True, "source": "test", "problem": None}))
    monkeypatch.setattr(approvals, "load_config", lambda env=None: (BOT, {"configured": True, "source": "test", "problem": None}))
    monkeypatch.setattr(state, "GRANT_CONFIRM", "default")  # D3: default = out-of-band when the bot is configured
    monkeypatch.setattr(state, "APPROVAL_WAIT", 3)
    yield svc, api
    svc.stop()


def test_oob_approve_writes_the_grant(phone):
    svc, api = phone
    api.auto = "a"
    r = _call()
    assert r["granted"] is True and r["approved_via"] == "out-of-band" and r["approval"]["status"] == "approved"
    assert r["command"] == "git push origin main" and 590 <= r["expires_in_s"] <= 600
    text = api.sent[-1]["text"]
    assert "git push" in text and "Branch: main" in text and "Remote: origin" in text and r["approval"]["match_code"] in text
    live = grants.live_grants(STATE, SID)
    assert len(live) == 1 and live[0]["approved_via"] == "out-of-band" and live[0]["window_pid"] == 4242
    assert _hook(_bash("git push origin main"))[1]["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert tools._approval_view(SID)["approval"]["status"] == "used"  # the hook consumed it


def test_oob_deny_writes_nothing(phone):
    svc, api = phone
    api.auto = "d"
    r = _call()
    assert r["granted"] is False and r["outcome"] == "denied_by_owner" and grants.live_grants(STATE, SID) == []
    assert "window's own permission prompt" in r["next_step"]
    r = _call()
    assert r["outcome"] == "refused" and "denied this a moment ago" in r["reason"]


def test_oob_pending_then_approved_later_shows_in_deck_and_get_reply(phone, monkeypatch):
    svc, api = phone
    monkeypatch.setattr(state, "APPROVAL_WAIT", 0)
    r = _call()
    assert r["granted"] is False and r["outcome"] == "pending_owner" and "Don't call again" in r["next_step"]
    assert grants.live_grants(STATE, SID) == []
    view = tools._approval_view(SID)["approval"]
    assert view["status"] == "pending" and view["match_code"] == r["approval"]["match_code"] and view["expires_in_s"] > 100
    monkeypatch.setattr(tools, "_get_reply", lambda sid, w: {"reply_status": "done"})
    assert tools.get_reply(SID, 0)["approval"]["status"] == "pending"
    assert svc.handle_update(api.press("a")) == "approved"
    assert len(grants.live_grants(STATE, SID)) == 1
    assert tools.get_reply(SID, 0)["approval"]["status"] == "approved"


def test_oob_timeout_and_channel_failure_write_nothing(phone, monkeypatch):
    svc, api = phone
    api.fail_send = "URLError"
    r = _call()
    assert r["granted"] is False and r["outcome"] == "approval_channel_error" and grants.live_grants(STATE, SID) == []
    assert "window's own permission prompt" in r["next_step"]
    api.fail_send = None
    monkeypatch.setattr(state, "APPROVAL_WAIT", 0)
    r = _call()
    svc.clock = lambda: time.time() + approvals.PENDING_TTL + 1
    svc.expire_due()
    assert tools._approval_view(SID)["approval"]["status"] == "expired" and grants.live_grants(STATE, SID) == []


def test_oob_approval_rechecks_the_remote(phone, monkeypatch):
    svc, api = phone
    monkeypatch.setattr(state, "APPROVAL_WAIT", 0)
    _call()
    git("remote", "set-url", "--push", "origin", str(TMP / "other.git"), cwd=TMP / "work")
    try:
        assert svc.handle_update(api.press("a")) == "failed"
    finally:
        git("remote", "set-url", "--push", "origin", str(TMP / "origin.git"), cwd=TMP / "work")
    assert grants.live_grants(STATE, SID) == [] and "changed" in tools._approval_view(SID)["approval"]["detail"]


def test_oob_self_check_shows_the_channel_without_secrets(phone):
    rep = tools._approval_report()
    assert rep["phone"]["configured"] is True and rep["phone"]["poller"] in ("idle", "polling") and "last_poll_ok" in rep["phone"]
    assert rep["in_use"] == ["phone"] and rep["desktop"]["available"] is False and "turned off" in rep["desktop"]["reason"]
    assert tools._grants_report({})["effective_for_this_client"] == "out-of-band (phone)"
    dump = json.dumps(rep)
    assert BOT["token"] not in dump and str(CHAT) not in dump


# --- grant_action inside a Claude Code session (fleetdeck/host.py) ------------------------------------------------
@pytest.mark.parametrize("detected, outcome", [
    ({"session_id": SID, "signs": ["CLAUDE_CODE_SESSION_ID"]}, "refused_self_target"),
    ({"session_id": SID2, "signs": ["ancestor:registered"]}, "refused_in_claude_code"),
    ({"session_id": None, "signs": ["ancestor:claude"]}, "refused_in_claude_code"),
])
def test_grant_action_is_refused_inside_claude_code(window, monkeypatch, detected, outcome):
    monkeypatch.setattr(tools.host, "claude_code", lambda: detected)
    r = _call()
    assert r["granted"] is False and r["outcome"] == outcome and r["detected_by"] == detected["signs"]
    assert "Claude Desktop" in r["reason"] and ("grant itself" in r["reason"]) == (outcome == "refused_self_target")
    assert grants.live_grants(STATE, SID) == [] and grants.read_log(STATE, SID) == []


def test_self_check_reports_the_claude_code_host(monkeypatch):
    monkeypatch.setattr(tools.host, "claude_code", lambda: {"session_id": SID, "signs": ["CLAUDECODE"]})
    got = tools._claude_code_host_report()
    assert got["value"] is True and got["signs"] == ["CLAUDECODE"] and got["calling_session_known"] is True
    assert SID not in json.dumps(got)
    monkeypatch.setattr(tools.host, "claude_code", lambda: None)
    assert tools._claude_code_host_report() == {"value": False, "from": "detected"}
