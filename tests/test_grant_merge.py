"""Merge grants (docs/grant-action.md §12): reading `git merge` commands, the decision table (pin, branch, form, one
use, expiry, conflicts), the hook log, and grant_action(action="git_merge") with client approval and out-of-band
approval through a fake phone. Real git in a temporary folder — nothing leaves the machine and no window is opened.

    uv run pytest tests/test_grant_merge.py
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import anyio
import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-merge-")).resolve()
STATE = TMP / "state"
PROFILES = TMP / "profiles"
os.environ.update(FLEETDECK_STATE=str(STATE), FLEETDECK_PROJECTS_DIR=str(TMP / "p"), FLEETDECK_REGISTRY_DIR=str(TMP / "r"),
                  FLEETDECK_NO_FALLBACK="1", FLEETDECK_SETTINGS_PROFILES=str(PROFILES), FLEETDECK_ALLOWED_ROOTS=str(TMP),
                  GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
for k in ("FLEETDECK_GRANT_CONFIRM", "FLEETDECK_ALLOW_UNRESTRICTED_BASH", "FLEETDECK_ALLOW_BROAD_WRITE"):
    os.environ.pop(k, None)
REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fakes.fake_telegram import CHAT, FakeAPI  # noqa: E402

from fleetdeck import approvals, grants, state, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run
SID = "33333333-3333-4333-8333-333333333333"
SID2 = "44444444-4444-4444-8444-444444444444"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
REPO = TMP / "work"
WORK = str(REPO)


def git(*args, cwd=REPO, check=True):
    return subprocess.run(["git", *args], cwd=cwd, check=check, capture_output=True, text=True,
                          env={**os.environ, **GIT_ENV})


def commit(msg, path="f.txt", text=None):
    (REPO / path).write_text(text if text is not None else msg + "\n")
    git("add", path)
    git("commit", "-q", "-m", msg)


def tip(branch):
    return git("rev-parse", f"refs/heads/{branch}").stdout.strip()


@pytest.fixture(autouse=True)
def repo():
    """work/: main (one commit) and feature (two commits on top), checked out on main. Fresh for every test."""
    shutil.rmtree(REPO, ignore_errors=True)
    shutil.rmtree(STATE, ignore_errors=True)
    STATE.mkdir(parents=True)
    git("init", "-q", "-b", "main", WORK, cwd=TMP)
    commit("base")
    git("switch", "-q", "-c", "feature")
    commit("one", "a.txt")
    commit("two", "b.txt")
    git("switch", "-q", "main")
    yield


def _grant(source="feature", into="main", sha=None, sid=SID, now=None):
    rec = grants.new_merge_record(session_id=sid, window_pid=1, window_proc_start="1", repo=WORK, source=source,
                                  into=into, source_sha=sha or tip(source), commits=2, approved_via="test", now=now)
    grants.write_grant(STATE, rec)
    return rec


def _decide(cmd, sid=SID, cwd=WORK):
    return grants.decide(STATE, sid, cwd, cmd)


# --- reading commands ------------------------------------------------------------------------------------------------
SIMPLE = ["git merge feature", "git merge --no-ff feature", "git merge --ff-only feature", "git merge --no-edit feature",
          "git merge --no-ff --no-edit feature", "git merge --no-edit --ff-only feature", "git merge 'feature'"]
OTHER = ["git merge -m msg feature", "git merge --squash feature", "git merge -s ours feature", "git merge -X theirs feature",
         "git merge --allow-unrelated-histories feature", "git merge feature other", "git merge", "git -C . merge feature",
         "git merge feature && echo ok", "git merge --no-ff --ff-only feature", "git merge feature --no-ff",
         "git merge $B", "cd /tmp && git merge feature; echo", "sh -c 'git merge feature'", "git merge -- feature",
         "git merge --no-commit feature", "git merge HEAD"]
NONE = ["git merge --abort", "git merge --continue", "git merge --quit", "git status", "git log --merges",
        "git commit -m 'merge feature'", "echo merge"]


@pytest.mark.parametrize("cmd", SIMPLE)
def test_simple_merge_forms(cmd):
    assert grants.classify(cmd) == ("merge", {"source": "feature"})


@pytest.mark.parametrize("cmd", OTHER)
def test_other_merge_forms(cmd):
    assert grants.classify(cmd)[0] == "merge_other"


@pytest.mark.parametrize("cmd", NONE)
def test_merge_control_and_other_commands_get_no_decision(cmd):
    assert grants.classify(cmd)[0] == "none"
    assert _decide(cmd) is None


def test_cd_merge_reading():
    assert grants.classify(f"cd {WORK} && git merge --no-ff feature") == ("merge", {"source": "feature", "cd": WORK})
    assert grants.classify("cd a && cd b && git merge feature")[0] == "merge_other"


def test_push_force_check_still_wins():
    assert grants.classify("git merge feature && git push -f origin main")[0] == "deny"


# --- decision table ----------------------------------------------------------------------------------------------------
def test_without_a_merge_grant_merges_into_a_protected_branch_are_asked():
    d = _decide("git merge feature")
    assert d["decision"] == "ask" and "protected branch main" in d["reason"] and d["into"] == "main"
    assert _decide("git merge -m x feature")["decision"] == "ask"  # a plain git merge: its target is the cwd's branch
    grants.write_grant(STATE, grants.new_record(session_id=SID, window_pid=1, window_proc_start="1", repo=WORK,
                                                remote="origin", remote_url="x", branch="main", approved_via="test"))
    d = _decide("git merge -m x feature")  # a live push grant doesn't turn a merge form into a deny
    assert d["decision"] == "ask" and "protected branch main" in d["reason"]


def test_without_a_merge_grant_other_merges_follow_the_window_rules():
    git("switch", "-q", "-c", "topic")
    for cmd in ("git merge feature", "git merge --no-ff feature", "git merge -m x feature", "git merge --squash feature"):
        assert _decide(cmd) is None, cmd
    assert grants.read_log(STATE) == []


@pytest.mark.parametrize("cmd", ["git -C . merge feature", "git merge feature && echo ok", f"cd {WORK} && git merge feature",
                                 "sh -c 'git merge feature'", "git merge $B"])
def test_without_a_merge_grant_an_unclear_target_is_asked(cmd):
    git("switch", "-q", "-c", "topic")  # even on an unprotected branch: the command may merge elsewhere
    d = _decide(cmd)
    assert d["decision"] == "ask" and "can't tell which branch" in d["reason"]


def test_without_a_merge_grant_detached_head_or_no_repo_is_asked():
    git("switch", "-q", "--detach", "main")
    assert "can't tell which branch" in _decide("git merge feature")["reason"]
    assert _decide("git merge feature", cwd=str(TMP))["decision"] == "ask"


def test_protected_list_comes_from_the_server_file():
    assert grants.read_protected(STATE) == ("main", "master")  # no file: the default
    grants.write_protected(STATE, ["release", "main"])
    f = grants.grants_dir(STATE) / "protected_branches.json"
    assert oct(f.stat().st_mode & 0o777) == "0o600" and grants.read_protected(STATE) == ("release", "main")
    git("switch", "-q", "-c", "release")
    assert _decide("git merge feature")["decision"] == "ask"
    git("switch", "-q", "-c", "master")
    assert _decide("git merge feature") is None  # master isn't in the list any more
    f.write_text("{broken")
    assert grants.read_protected(STATE) == ("main", "master") and _decide("git merge feature")["decision"] == "ask"


@pytest.mark.parametrize("raw, want", [(None, ("main", "master")), ("", ("main", "master")), ("prod", ("prod",)),
                                       (" main , release/1 ,main", ("main", "release/1")), ("-x,a..b", ("main", "master"))])
def test_parse_protected(raw, want):
    assert grants.parse_protected(raw) == want


def test_merge_grant_allows_once_then_asks():
    rec = _grant()
    d = _decide("git merge --no-ff --no-edit feature")
    assert d["decision"] == "allow" and d["grant_id"] == rec["grant_id"] and d["into"] == "main"
    assert grants.live_grants(STATE, SID) == []
    d = _decide("git merge --no-ff --no-edit feature")
    assert d["decision"] == "ask" and "no live merge grant" in d["reason"]


def test_every_simple_form_uses_the_grant():
    for cmd in SIMPLE:
        _grant()
        assert _decide(cmd)["decision"] == "allow", cmd


def test_new_commit_on_the_source_voids_the_pin():
    _grant()
    git("switch", "-q", "feature")
    commit("three", "c.txt")
    git("switch", "-q", "main")
    d = _decide("git merge --no-ff feature")
    assert d["decision"] == "ask" and "moved since the owner approved" in d["reason"]
    assert len(grants.live_grants(STATE, SID)) == 1  # kept (it can't be used any more; it expires)


def test_wrong_branch_checked_out_is_denied_with_the_switch():
    _grant()
    git("switch", "-q", "-c", "elsewhere")
    d = _decide("git merge --no-ff feature")
    assert d["decision"] == "deny" and "git switch main" in d["reason"] and "not the owner refusing" in d["reason"]
    assert len(grants.live_grants(STATE, SID)) == 1
    git("switch", "-q", "main")
    assert _decide("git merge --no-ff feature")["decision"] == "allow"


def test_detached_head_is_not_into():
    _grant()
    git("switch", "-q", "--detach", "main")
    d = _decide("git merge feature")
    assert d["decision"] == "deny" and "detached" in d["reason"]


def test_other_source_or_repository_is_asked():
    _grant()
    git("branch", "other", "feature")
    assert _decide("git merge other")["decision"] == "ask"
    other = TMP / "elsewhere"
    shutil.rmtree(other, ignore_errors=True)
    git("clone", "-q", WORK, str(other), cwd=TMP)
    git("switch", "-q", "-c", "feature", "origin/feature", cwd=other)
    git("switch", "-q", "main", cwd=other)
    assert _decide("git merge feature", cwd=str(other))["decision"] == "ask"
    assert _decide("git merge feature", sid=SID2)["decision"] == "ask"
    assert len(grants.live_grants(STATE, SID)) == 1


def test_a_tag_of_the_same_name_is_asked():
    _grant()
    git("tag", "feature", "main")
    d = _decide("git merge feature")
    assert d["decision"] == "ask" and "tag" in d["reason"]


def test_expired_merge_grant_is_asked():
    _grant(now=time.time() - grants.GRANT_TTL - 1)
    assert _decide("git merge feature")["decision"] == "ask"


@pytest.mark.parametrize("cmd", ["git merge -m x feature", "git merge --squash feature", "git -C . merge feature",
                                 "git merge feature && git log", f"cd {TMP} && git merge feature"])
def test_other_forms_are_denied_with_the_exact_form_while_a_grant_is_live(cmd):
    _grant()
    d = _decide(cmd)
    assert d["decision"] == "deny" and "`git merge --no-ff --no-edit feature`" in d["reason"]
    assert "not the owner refusing the merge" in d["reason"] and "on branch `main`" in d["reason"]
    assert len(grants.live_grants(STATE, SID)) == 1


def test_cd_merge_into_the_repo_is_allowed():
    _grant()
    assert _decide(f"cd {WORK} && git merge --no-ff --no-edit feature", cwd=str(TMP))["decision"] == "allow"


def test_a_conflict_uses_the_grant_up():
    git("switch", "-q", "feature")
    commit("feature side", "f.txt", "feature\n")
    git("switch", "-q", "main")
    commit("main side", "f.txt", "main\n")
    _grant()
    assert _decide("git merge --no-ff --no-edit feature")["decision"] == "allow"
    r = git("merge", "--no-ff", "--no-edit", "feature", check=False)
    assert r.returncode != 0 and "CONFLICT" in r.stdout
    assert grants.live_grants(STATE, SID) == []
    assert _decide("git merge --no-ff --no-edit feature")["decision"] == "ask"
    assert _decide("git merge --abort") is None  # the window's normal rules
    git("merge", "--abort")


def test_merge_after_allow_really_merges_the_pinned_commit():
    pinned = tip("feature")
    _grant()
    assert _decide("git merge --no-ff --no-edit feature")["decision"] == "allow"
    git("merge", "--no-ff", "--no-edit", "feature")
    assert git("merge-base", "--is-ancestor", pinned, "main", check=False).returncode == 0


def test_hook_logs_merge_fields():
    rec = _grant()
    out = io.StringIO()
    payload = {"session_id": SID, "cwd": WORK, "hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": "git merge --no-ff feature"}}
    assert grants.hook_main(["--state", str(STATE)], stdin=io.StringIO(json.dumps(payload)), stdout=out) == 0
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "allow"
    e = grants.read_log(STATE, SID)[-1]
    assert e["action"] == "git_merge" and e["source"] == "feature" and e["into"] == "main" and e["grant_id"] == rec["grant_id"]


# --- grant_action(action="git_merge") ------------------------------------------------------------------------------
@pytest.fixture
def window(monkeypatch):
    PROFILES.mkdir(mode=0o700, exist_ok=True)
    PROFILES.chmod(0o700)
    shutil.copy(REPO_ROOT / "examples/settings-profiles/grant.json", PROFILES / "grant.json")
    (PROFILES / "grant.json").chmod(0o600)
    opt = {"sid": SID, "window_name": "w", "window_cwd": WORK, "label": "w — xterm · work", "stable_label": "w — xterm · work"}
    monkeypatch.setattr(claude, "_window_options", lambda: [opt])
    monkeypatch.setattr(claude, "_session_id", lambda t: t)
    monkeypatch.setattr(claude, "_registry_entry", lambda sid: {"pid": 4242, "procStart": "99", "cwd": WORK} if sid == SID else None)
    monkeypatch.setattr(state, "_opened_load", lambda: {SID: {"prompt": "p", "at": "x", "settings_profile": "grant"}})
    monkeypatch.setattr(state, "GRANT_CONFIRM", "client-approval")


def _call(**kw):
    args = {"target": SID, "target_label": "w — xterm · work", "action": "git_merge", "source": "feature", **kw}
    return anyio.run(lambda: tools.grant_action(None, **args))


def test_grant_action_merge_writes_a_pinned_grant(window):
    r = _call()
    assert r["granted"] and r["action"] == "git_merge" and r["into"] == "main" and r["commits"] == 2
    assert r["source_commit"] == tip("feature")[:8] and r["window_branch"] == "main"
    assert r["command"] == "git merge --no-ff --no-edit feature" and "git switch" not in r["next_step"]
    assert "separate grant" in r["next_step"] and "feature at " + tip("feature")[:8] in r["approval"]
    live = grants.live_grants(STATE, SID)
    assert len(live) == 1 and live[0]["params"]["source_sha"] == tip("feature")
    assert _decide(r["command"])["decision"] == "allow"
    g = tools._grant_events(SID)
    assert [e["decision"] for e in g] == ["granted"] and g[0]["source"] == "feature" and g[0]["into"] == "main"


def test_into_may_be_unprotected_and_the_setting_reaches_the_hook(window, monkeypatch):
    git("branch", "topic", "main")
    r = _call(into="topic")
    assert r["granted"] and r["into"] == "topic" and r["into_protected"] is False
    assert _call()["into_protected"] is True
    monkeypatch.setattr(state, "PROTECTED_BRANCHES", "prod, main")
    g = tools._grants_report({})["protected_branches"]
    assert g["value"] == ["prod", "main"] and "asked" in g["meaning"]
    assert grants.read_protected(STATE) == ("prod", "main")


def test_self_check_shows_the_default_protected_branches(window):
    g = tools._grants_report({})["protected_branches"]
    assert g["value"] == ["main", "master"] and g["from"] == "default"


def test_next_step_says_to_switch_first(window):
    git("switch", "-q", "feature")
    r = _call()
    assert r["window_branch"] == "feature" and "git switch main" in r["next_step"]


def test_deck_status_shows_the_merge_grant(window):
    _call()
    live = tools._deck_grant(SID)["grant"]["live"]
    assert live["action"] == "git_merge" and live["source"] == "feature" and live["into"] == "main"
    assert live["source_commit"] == tip("feature")[:8] and live["command"] == "git merge --no-ff --no-edit feature"


@pytest.mark.parametrize("kw, why", [
    ({"source": "main"}, "same branch"), ({"source": "nosuch"}, "isn't a local branch"),
    ({"into": "nosuch"}, "isn't a local branch"), ({"source": "a..b"}, "source is not a valid"),
    ({"remote": "origin"}, "not remote/branch"), ({"into": "-x"}, "into is not a valid"),
])
def test_merge_argument_checks(window, kw, why):
    with pytest.raises(ValueError, match=why):
        _call(**kw)
    assert grants.live_grants(STATE, SID) == []


def test_nothing_to_merge_is_refused(window):
    git("merge", "-q", "--ff-only", "feature")
    with pytest.raises(ValueError, match="Nothing to merge"):
        _call()


def test_push_arguments_are_refused_with_merge_fields(window):
    with pytest.raises(ValueError, match="not source/into"):
        anyio.run(lambda: tools.grant_action(None, SID, "w — xterm · work", "origin", "main", source="feature"))


# --- out of band (fake phone) ------------------------------------------------------------------------------------------
BOT = {"token": "123456789:AAH" + "x" * 32, "chat_id": CHAT, "user_id": CHAT, "source": "test"}


@pytest.fixture
def phone(window, monkeypatch):
    api = FakeAPI(approvals.ChannelError)
    svc = approvals.ApprovalService(STATE, BOT, api=api, poll_timeout=0, sleep=lambda s: time.sleep(0.01),
                                    handlers={"grant": tools._approve_grant, "close_window": tools._approve_close})
    api.svc = svc
    monkeypatch.setattr(tools, "_approval_service", lambda: (svc, {"configured": True, "channels": {}}))
    monkeypatch.setattr(state, "GRANT_CONFIRM", "out-of-band")
    monkeypatch.setattr(state, "APPROVAL_WAIT", 3)
    yield svc, api
    svc.stop()


def test_oob_merge_message_and_approve(phone):
    svc, api = phone
    api.auto = "a"
    r = _call()
    assert r["granted"] is True and r["approved_via"] == "out-of-band" and r["approval"]["status"] == "approved"
    text = api.sent[-1]["text"]
    assert "git merge into main" in text and "Merge: feature → main" in text
    assert f"Commit: {tip('feature')[:8]} (2 commits)" in text and r["approval"]["match_code"] in text
    live = grants.live_grants(STATE, SID)
    assert len(live) == 1 and live[0]["action"] == "git_merge" and live[0]["approved_via"] == "out-of-band"
    assert _decide("git merge --no-ff --no-edit feature")["decision"] == "allow"


def test_oob_merge_rechecks_the_pin_on_approve(phone, monkeypatch):
    svc, api = phone
    monkeypatch.setattr(state, "APPROVAL_WAIT", 0)
    r = _call()
    assert r["outcome"] == "pending_owner" and r["source_commit"] == tip("feature")[:8]
    git("switch", "-q", "feature")
    commit("late", "late.txt")
    git("switch", "-q", "main")
    assert svc.handle_update(api.press("a")) == "failed"
    assert grants.live_grants(STATE, SID) == [] and "moved since the request" in tools._approval_view(SID)["approval"]["detail"]


def test_oob_merge_deny_writes_nothing(phone):
    svc, api = phone
    api.auto = "d"
    r = _call()
    assert r["granted"] is False and r["outcome"] == "denied_by_owner" and grants.live_grants(STATE, SID) == []
