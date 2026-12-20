"""One-time grants for hard-to-undo actions (docs/grant-action.md), and the `fleetdeck-grant-hook` program.

The server writes a grant when the owner approves `grant_action`; the hook — a Claude Code PreToolUse hook in windows
opened with a grant profile — allows a matching command once and deletes the grant. Actions:
- `git push`, compared on repository, remote (name and URL) and branch; force pushes, branch deletion, --mirror and
  --prune are always denied.
- `git merge <source>` into the branch the window is on, compared on repository, current branch (`into`) and the
  source's tip commit pinned at the request (docs/grant-action.md §12).

Standard library only, and nothing from the rest of the package except fleetdeck.audit (standard library only too,
no settings): the hook starts for every Bash call in such a window, so it must start fast and must not depend on the
server's settings (the window's environment has no FLEETDECK_* variables). The hook's allow (grant used) and deny
decisions also go to the approval audit record (fleetdeck/audit.py)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path

from fleetdeck import audit

GRANT_TTL = 600  # seconds (owner decision G10)
GIT_PUSH = "git_push"
GIT_MERGE = "git_merge"
ACTIONS = (GIT_PUSH, GIT_MERGE)
HOOK_PROGRAM = "fleetdeck-grant-hook"
DEFAULT_PROTECTED = ("main", "master")  # merges into these are asked without a grant (FLEETDECK_PROTECTED_BRANCHES)
_PROTECTED_FILE = "protected_branches.json"
_LOG_MAX = 1024 * 1024
_SID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_GID_RE = re.compile(r"^[0-9a-f]{32}$")


def default_state_root() -> Path:
    """The same folder the server uses (state._default_state_root), for a hook started without --state."""
    raw = os.environ.get("FLEETDECK_STATE")
    if raw:
        return Path(os.path.expanduser(raw))
    new, old = Path.home() / ".local/state/fleetdeck", Path.home() / ".local/state/claude-cli-mcp"
    return old if old.exists() and not new.exists() else new


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

_REMOTE_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._-]{0,63}$")


def valid_remote(name) -> bool:
    return isinstance(name, str) and bool(_REMOTE_RE.match(name))


def valid_branch(name) -> bool:
    """A branch name fleetdeck accepts: git's check-ref-format rules, plus no leading '-' and not HEAD."""
    if not isinstance(name, str) or not 0 < len(name) <= 200 or name in ("HEAD", "@"):
        return False
    if name.startswith(("-", "/", ".")) or name.endswith(("/", ".", ".lock")):
        return False
    if ".." in name or "//" in name or "@{" in name or "/." in name:
        return False
    return not any(c in name for c in " ~^:?*[\\") and not any(ord(c) < 32 or ord(c) == 127 for c in name)


def redact_url(url: str | None) -> str | None:
    """A remote URL without credentials (https://user:token@host/… → https://host/…), for display and logs."""
    if not url:
        return url
    return re.sub(r"^([a-z][a-z0-9+.-]*://)[^/@\s]*@", r"\1", url, flags=re.I)


def url_digest(url: str) -> str:
    """Grant records keep a digest of the remote URL, not the URL (it may carry a token)."""
    return hashlib.sha256(url.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Reading a command (docs/grant-action.md §4)
# ---------------------------------------------------------------------------

# Options that rewrite or remove remote refs: always denied, also as unambiguous abbreviations (git accepts those).
_DANGEROUS_LONG = ("force", "force-with-lease", "force-if-includes", "mirror", "prune", "delete")
_SEGMENT_SPLIT = re.compile(r"[;&|\n\r()`{}<>]|\$\(")
_GLOBAL_WITH_ARG = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env",
                    "--super-prefix", "--list-cmds"}
# Shell characters that make a command more than one plain `git push`: operators, subshells, substitutions,
# globs, history, comments, escapes, home expansion.
_UNSAFE_CHARS = set(";&|<>$`(){}\\!#*?[]~\n\r")
_SAFE_PUSH_OPTS = {"-u", "--set-upstream", "-q", "--quiet", "-v", "--verbose", "--porcelain"}


def _norm_word(w: str) -> str:
    return w.replace("'", "").replace('"', "").replace("\\", "")


def _push_segments(cmd: str) -> list[list[str]]:
    """For every `git … push …` in the command (also inside compound commands, `sh -c "…"`, quotes or escapes),
    the words after `push`. A rough reading on purpose: it is used to deny and to ask, never to allow."""
    return _git_segments(cmd, "push")


def _git_segments(cmd: str, sub: str) -> list[list[str]]:
    """The words after `<sub>` for every `git … <sub> …` in the command (rough, as _push_segments)."""
    out = []
    for seg in _SEGMENT_SPLIT.split(cmd):
        words = [_norm_word(w) for w in seg.split()]
        for i, w in enumerate(words):
            if w != "git" and not w.endswith("/git"):
                continue
            j = i + 1
            while j < len(words) and words[j].startswith("-"):
                j += 2 if words[j] in _GLOBAL_WITH_ARG else 1
            if j < len(words) and words[j] == sub:
                out.append(words[j + 1:])
    return out


def force_reason(cmd: str) -> str | None:
    """Why this command counts as a force push, branch deletion, --mirror or --prune (→ always deny), else None."""
    for rest in _push_segments(cmd):
        for w in rest:
            if w.startswith("--"):
                name = w[2:].split("=", 1)[0]
                if name and any(d.startswith(name) for d in _DANGEROUS_LONG):
                    return f"git push {w} rewrites or removes remote refs"
            elif re.fullmatch(r"-[A-Za-z]+", w) and ({"f", "d"} & set(w[1:])):
                return f"git push {w} (force or delete) rewrites or removes remote refs"
            elif w.startswith("+") and len(w) > 1:
                return f"refspec {w} is a force push"
            elif w.startswith(":") and len(w) > 1:
                return f"refspec {w} deletes a remote branch"
            elif ":+" in w:
                return f"refspec {w} is a force push"
    return None


def parse_simple_push(cmd: str) -> tuple[dict | None, str | None]:
    """The one form a grant can allow: `git push [-u|-q|-v|--porcelain…] <remote> <branch>`, nothing else.
    → ({"remote", "branch"}, None), or (None, why it isn't that form)."""
    if any(c in _UNSAFE_CHARS for c in cmd):
        return None, "the command uses shell syntax (operators, substitutions, globs, escapes or several commands)"
    try:
        words = shlex.split(cmd)
    except ValueError:
        return None, "the command can't be parsed"
    if len(words) < 2 or words[0] != "git" or words[1] != "push":
        return None, "only a plain `git push <remote> <branch>` can use a grant (no `git -C`, `-c` or other options before push)"
    pos: list[str] = []
    for w in words[2:]:
        if w.startswith("-"):
            if pos or w not in _SAFE_PUSH_OPTS:
                return None, f"option {w} isn't accepted with a grant"
        else:
            pos.append(w)
    if len(pos) != 2:
        return None, "remote and branch must both be given: git push <remote> <branch>"
    remote, ref = pos
    if ref.startswith("refs/heads/"):
        branch = ref[len("refs/heads/"):]
    elif ":" in ref:
        src, _, dst = ref.partition(":")
        if src != dst:
            return None, f"refspec {ref} pushes to a different branch"
        branch = src
    else:
        branch = ref
    if not valid_remote(remote) or not valid_branch(branch):
        return None, "remote or branch name not accepted"
    return {"remote": remote, "branch": branch}, None


_MERGE_OPTS = {"--no-ff", "--ff-only", "--no-edit"}
# Not a merge of new work: finishing or abandoning one in progress follows the window's normal rules.
_MERGE_CONTROL = {"--abort", "--continue", "--quit"}


def parse_simple_merge(cmd: str) -> tuple[dict | None, str | None]:
    """The form a merge grant can allow: `git merge [--no-ff | --ff-only] [--no-edit] <source>`, nothing else (no -m,
    --squash, -s/-X, --allow-unrelated-histories, several sources). → ({"source"}, None), or (None, why not)."""
    if any(c in _UNSAFE_CHARS for c in cmd):
        return None, "the command uses shell syntax (operators, substitutions, globs, escapes or several commands)"
    try:
        words = shlex.split(cmd)
    except ValueError:
        return None, "the command can't be parsed"
    if len(words) < 2 or words[0] != "git" or words[1] != "merge":
        return None, "only a plain `git merge <source>` can use a grant (no `git -C`, `-c` or other options before merge)"
    pos: list[str] = []
    opts: set[str] = set()
    for w in words[2:]:
        if w.startswith("-"):
            if pos or w not in _MERGE_OPTS:
                return None, f"option {w} isn't accepted with a merge grant"
            opts.add(w)
        else:
            pos.append(w)
    if {"--no-ff", "--ff-only"} <= opts:
        return None, "--no-ff and --ff-only together"
    if len(pos) != 1:
        return None, "exactly one source branch: git merge <source>"
    if not valid_branch(pos[0]):
        return None, "source branch name not accepted"
    return {"source": pos[0]}, None


# `cd <dir> && git push <remote> <branch>` / `cd <dir> && git merge <source>`: the one compound form a grant accepts
# (the folder is checked in decide).
_CD_PUSH = re.compile(r"\s*cd\s+(?P<dir>[^;&|<>$`(){}\\!#*?\[\]\n\r]+?)\s*&&\s*(?P<push>git\s+push\b.*)", re.S)
_CD_MERGE = re.compile(r"\s*cd\s+(?P<dir>[^;&|<>$`(){}\\!#*?\[\]\n\r]+?)\s*&&\s*(?P<push>git\s+merge\b.*)", re.S)


def _cd_word(m) -> str | None:
    try:
        words = shlex.split(m["dir"])
    except ValueError:
        return None
    if len(words) != 1 or words[0].startswith("-") or ("~" in words[0] and not (words[0] == "~" or
                                                                              (words[0].startswith("~/") and "~" not in words[0][1:]))):
        return None
    return words[0]


def parse_cd_merge(cmd: str) -> dict | None:
    """`cd <dir> && <simple merge>` → {"source", "cd"}, else None (same folder rules as parse_cd_push)."""
    m = _CD_MERGE.fullmatch(cmd)
    word = _cd_word(m) if m else None
    if not word:
        return None
    params, _ = parse_simple_merge(m["push"])
    return {**params, "cd": word} if params else None


def parse_cd_push(cmd: str) -> dict | None:
    """`cd <dir> && <simple push>` → {"remote", "branch", "cd": <dir as written>}, else None. One plain folder word
    (quotes allowed; `~` only as `~` or `~/…`; no options such as `cd -`), then exactly one simple push."""
    m = _CD_PUSH.fullmatch(cmd)
    if not m:
        return None
    try:
        words = shlex.split(m["dir"])
    except ValueError:
        return None
    if len(words) != 1 or words[0].startswith("-") or ("~" in words[0] and not (words[0] == "~" or
                                                                              (words[0].startswith("~/") and "~" not in words[0][1:]))):
        return None
    params, _ = parse_simple_push(m["push"])
    return {**params, "cd": words[0]} if params else None


def cd_target(word: str, cwd: str | None) -> str | None:
    """The folder `cd <word>` goes to, normalized (~, relative to cwd, symbolic links resolved)."""
    path = os.path.expanduser(word)
    if not os.path.isabs(path):
        if not cwd:
            return None
        path = os.path.join(cwd, path)
    return os.path.realpath(path)


def classify(cmd: str, aliases=lambda: set()) -> tuple[str, object]:
    """→ ("deny", reason) | ("push", params) | ("push_other", reason) | ("merge", params) | ("merge_other", reason)
    | ("alias", reason) | ("none", None).
    params may carry "cd" (the folder of a `cd <dir> && git push|merge …`; decide checks it).
    `aliases` returns the git alias names configured where the command runs (called only when needed)."""
    why = force_reason(cmd)
    if why:
        return "deny", why
    params, not_simple = parse_simple_push(cmd)
    if params:
        return "push", params
    cd_push = parse_cd_push(cmd)
    if cd_push:
        return "push", cd_push
    if _push_segments(cmd):
        return "push_other", not_simple
    merges = [r for r in _git_segments(cmd, "merge") if not (set(r) & _MERGE_CONTROL)]
    if merges:
        params, not_simple = parse_simple_merge(cmd)
        if params:
            return "merge", params
        cd_merge = parse_cd_merge(cmd)
        if cd_merge:
            return "merge", cd_merge
        return "merge_other", not_simple
    try:
        words = shlex.split(cmd)
    except ValueError:
        words = cmd.split()
    if len(words) >= 2 and words[0] == "git" and not words[1].startswith("-") and words[1] in aliases():
        return "alias", f"git {words[1]} is an alias, which can expand to a push"
    return "none", None


# ---------------------------------------------------------------------------
# git facts (read-only calls)
# ---------------------------------------------------------------------------

def _git(args: list[str], cwd: str | Path | None) -> str | None:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    try:
        r = subprocess.run(["git", *args], cwd=str(cwd) if cwd else None, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def git_toplevel(path: str | Path | None) -> str | None:
    if not path or not Path(path).is_dir():
        return None
    top = _git(["rev-parse", "--show-toplevel"], path)
    return os.path.realpath(top) if top else None


def remote_push_url(repo: str | Path, remote: str) -> str | None:
    if not valid_remote(remote):
        return None
    return _git(["remote", "get-url", "--push", remote], repo) or None


def current_branch(repo: str | Path | None) -> str | None:
    """The branch checked out in `repo` (None when detached or not a repository)."""
    return _git(["symbolic-ref", "--quiet", "--short", "HEAD"], repo) if repo else None


def branch_tip(repo: str | Path | None, branch: str) -> str | None:
    """The commit `git merge <branch>` would take: the local branch's tip, and only when the bare name resolves to
    that same commit (a tag or another ref of the same name, which git prefers, makes it None)."""
    if not repo or not valid_branch(branch):
        return None
    local = _git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}"], repo)
    dwim = _git(["rev-parse", "--verify", "--quiet", f"{branch}^{{commit}}"], repo)
    return local if local and local == dwim else None


def commits_between(repo: str | Path, into: str, source: str) -> int | None:
    """How many commits of `source` aren't in `into` yet."""
    out = _git(["rev-list", "--count", f"refs/heads/{into}..refs/heads/{source}"], repo)
    return int(out) if out and out.isdigit() else None


def git_aliases(cwd: str | Path | None) -> set[str]:
    out = _git(["config", "--get-regexp", r"^alias\."], cwd) if cwd and Path(cwd).is_dir() else None
    return {line.split()[0][len("alias."):] for line in (out or "").splitlines() if line.startswith("alias.")}


# ---------------------------------------------------------------------------
# Grant records: <root>/grants/<session_id>/<grant_id>.json (folders 0700, files 0600)
# ---------------------------------------------------------------------------

def grants_dir(root: str | Path) -> Path:
    return Path(root) / "grants"


def _session_dir(root, sid: str) -> Path:
    if not isinstance(sid, str) or not _SID_RE.match(sid):
        raise ValueError("invalid session id")
    return grants_dir(root) / sid


def _ensure_dir(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(p, 0o700)


def _load(p: Path) -> dict | None:
    try:
        d = json.loads(p.read_text())
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def new_record(*, session_id: str, window_pid: int | None, window_proc_start: str | None, repo: str, remote: str,
               remote_url: str, branch: str, approved_via: str, now: float | None = None) -> dict:
    return _record(GIT_PUSH, {"remote": remote, "remote_url_sha256": url_digest(remote_url), "branch": branch,
                              "force": False},
                   session_id=session_id, window_pid=window_pid, window_proc_start=window_proc_start, repo=repo,
                   approved_via=approved_via, now=now)


def new_merge_record(*, session_id: str, window_pid: int | None, window_proc_start: str | None, repo: str,
                     source: str, into: str, source_sha: str, commits: int | None, approved_via: str,
                     now: float | None = None) -> dict:
    return _record(GIT_MERGE, {"source": source, "into": into, "source_sha": source_sha, "commits": commits},
                   session_id=session_id, window_pid=window_pid, window_proc_start=window_proc_start, repo=repo,
                   approved_via=approved_via, now=now)


def _record(action: str, params: dict, *, session_id, window_pid, window_proc_start, repo, approved_via, now) -> dict:
    now = time.time() if now is None else now
    return {"v": 1, "grant_id": uuid.uuid4().hex, "session_id": session_id,
            "window_pid": window_pid, "window_proc_start": window_proc_start, "repo": os.path.realpath(repo),
            "action": action, "params": params,
            "created_at": now, "expires_at": now + GRANT_TTL, "approved_via": approved_via}


def grant_command(r: dict) -> str | None:
    """The exact command a grant record allows, as the window should run it."""
    p = r.get("params") or {}
    if r.get("action") == GIT_PUSH and p.get("remote") and p.get("branch"):
        return f"git push {p['remote']} {p['branch']}"
    if r.get("action") == GIT_MERGE and p.get("source"):
        return f"git merge --no-ff --no-edit {p['source']}"
    return None


def write_grant(root, record: dict) -> Path:
    """Write atomically (exclusive temp file, fsync, rename), then delete the window's other grants: a new grant
    replaces the previous one (G12)."""
    if not _GID_RE.match(str(record.get("grant_id", ""))):
        raise ValueError("invalid grant id")
    _ensure_dir(grants_dir(root))
    d = _session_dir(root, record["session_id"])
    _ensure_dir(d)
    final = d / f"{record['grant_id']}.json"
    tmp = d / f"{record['grant_id']}.json.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, json.dumps(record).encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    os.rename(tmp, final)
    for f in d.glob("*.json"):
        if f != final:
            f.unlink(missing_ok=True)
    return final


def live_grants(root, sid: str, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    try:
        d = _session_dir(root, sid)
    except ValueError:
        return []
    out = [r for f in sorted(d.glob("*.json")) if (r := _load(f)) and float(r.get("expires_at", 0)) > now]
    return out


def delete_session(root, sid: str) -> int:
    """Delete every grant of a window (on close, G12). → how many were live or pending."""
    try:
        d = _session_dir(root, sid)
    except ValueError:
        return 0
    n = 0
    for f in d.glob("*"):
        n += f.suffix == ".json"
        f.unlink(missing_ok=True)
    try:
        d.rmdir()
    except OSError:
        pass
    return n


def sweep(root, now: float | None = None) -> int:
    """Delete expired grants, leftovers of used/temporary files older than a minute, and empty window folders."""
    now = time.time() if now is None else now
    base, n = grants_dir(root), 0
    if not base.is_dir():
        return 0
    for d in base.iterdir():
        if not d.is_dir():
            continue
        for f in d.iterdir():
            try:
                if f.name.endswith(".json") and not f.name.endswith(".json.tmp"):
                    r = _load(f)
                    if r is None or float(r.get("expires_at", 0)) <= now:
                        f.unlink(missing_ok=True)
                        n += 1
                elif now - f.stat().st_mtime > 60:
                    f.unlink(missing_ok=True)
            except OSError:
                continue
        try:
            d.rmdir()
        except OSError:
            pass
    return n


def claim(root, sid: str, matches, now: float | None = None) -> dict | None:
    """Use one live grant of this window that `matches(record)`: rename it first (atomic — of two racing calls only
    one rename succeeds), check it again, delete it. → the used record, or None. A grant that fails after the rename
    is gone, so a failure never leads to a second use."""
    now = time.time() if now is None else now
    try:
        d = _session_dir(root, sid)
    except ValueError:
        return None
    for f in sorted(d.glob("*.json")):
        r = _load(f)
        if not r or float(r.get("expires_at", 0)) <= now or not matches(r):
            continue
        used = f.with_name(f"{f.stem}.used.{os.getpid()}.{uuid.uuid4().hex[:8]}")
        try:
            os.rename(f, used)
        except FileNotFoundError:
            continue  # another call took it
        try:
            r2 = _load(used)
            ok = bool(r2) and float(r2.get("expires_at", 0)) > time.time() and matches(r2)
        finally:
            used.unlink(missing_ok=True)
        if ok:
            return r2
    return None


# ---------------------------------------------------------------------------
# Protected branches: the server's setting, handed to the hook through the state folder (the window's environment has
# no FLEETDECK_* variables)
# ---------------------------------------------------------------------------

def parse_protected(raw: str | None) -> tuple[str, ...]:
    """'main, release/x' → ("main", "release/x"); invalid names are dropped; nothing valid → the default."""
    names = tuple(dict.fromkeys(n.strip() for n in (raw or "").split(",") if valid_branch(n.strip())))
    return names or DEFAULT_PROTECTED


def write_protected(root, branches) -> None:
    """Write the list for the hook (0600, atomic), only when it changed."""
    branches = list(branches)
    if read_protected(root) == tuple(branches):
        return
    base = grants_dir(root)
    _ensure_dir(base)
    tmp = base / f"{_PROTECTED_FILE}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps({"protected_branches": branches}).encode())
    finally:
        os.close(fd)
    os.rename(tmp, base / _PROTECTED_FILE)


def read_protected(root) -> tuple[str, ...]:
    """The list the hook uses: the server's file, or the default when it is missing or damaged."""
    d = _load(grants_dir(root) / _PROTECTED_FILE)
    names = d.get("protected_branches") if d else None
    if not isinstance(names, list):
        return DEFAULT_PROTECTED
    return parse_protected(",".join(n for n in names if isinstance(n, str)))


# ---------------------------------------------------------------------------
# Log: <root>/grants/log.jsonl (0600) — what fleetdeck reports grant use from
# ---------------------------------------------------------------------------

def log_event(root, entry: dict) -> None:
    base = grants_dir(root)
    _ensure_dir(base)
    p = base / "log.jsonl"
    try:
        if p.stat().st_size > _LOG_MAX:
            os.replace(p, base / "log.jsonl.1")
    except FileNotFoundError:
        pass
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, (json.dumps({"at": time.time(), **entry}) + "\n").encode())
    finally:
        os.close(fd)


def read_log(root, sid: str | None = None, since: float | None = None, limit: int = 20) -> list[dict]:
    p = grants_dir(root) / "log.jsonl"
    try:
        lines = p.read_text().splitlines()[-2000:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if (sid is None or e.get("session_id") == sid) and (since is None or e.get("at", 0) >= since):
            out.append(e)
    return out[-limit:]


# ---------------------------------------------------------------------------
# The hook
# ---------------------------------------------------------------------------

def _exact_form_reason(live: list[dict], why: str) -> str:
    """The deny reason when this window holds a live grant but the push or merge isn't in the form a grant allows.
    The model sees it (docs/grant-action.md Check 3), so it can retry in the exact form — no prompt for the owner to
    misread."""
    forms = [(c, g.get("repo") or "", g) for g in live if (c := grant_command(g))]
    merge = bool(forms) and forms[0][2].get("action") == GIT_MERGE
    what = "merge" if merge or (not forms and "merge" in why) else "push"
    if not forms:
        plain = "`git merge <source>`" if what == "merge" else "`git push <remote> <branch>`"
        return f"fleetdeck: {why}. Run the {what} as a plain {plain}, alone."
    allowed = "; ".join(f"`{c}` in {shlex.quote(r)}" for c, r, _ in forms)
    c, r, g = forms[0]
    extra = ("`-u` is fine" if not merge else
             f"`--ff-only` instead of `--no-ff`, or no `--no-edit`, are fine; the window must be on branch "
             f"`{(g.get('params') or {}).get('into')}`")
    return (f"fleetdeck: not run — {why}. This is not the owner refusing the {what}: this window holds a one-time grant "
            f"for exactly {allowed}. Run exactly `{c}` as its own command, with nothing before or after it (no &&, ;, "
            f"pipes, `git -C` or extra options; {extra}) — the grant then lets it through without a prompt. "
            f"Also accepted: `cd {shlex.quote(r)} && {c}`.")


def decide(root, sid: str | None, cwd: str | None, cmd: str, now: float | None = None) -> dict | None:
    """The hook's decision for one Bash command (docs/grant-action.md §4.3). None = no decision (normal rules)."""
    kind, info = classify(cmd, aliases=lambda: git_aliases(cwd))
    if kind == "none":
        return None
    if kind == "deny":
        return {"decision": "deny", "reason": f"fleetdeck: {info}. Never allowed through a grant."}
    action = GIT_MERGE if kind.startswith("merge") else GIT_PUSH
    live = [g for g in (live_grants(root, sid, now) if sid else []) if g.get("action") == action]
    if kind in ("push", "merge") and "cd" in info:  # only into the granted repository's own folder, exactly
        word = info.pop("cd")
        target = cd_target(word, cwd)
        if target and target in {g.get("repo") for g in live} and git_toplevel(target) == target:
            cwd = target
        else:
            kind, info = f"{kind}_other", f"`cd {word}` doesn't go to the granted repository's folder"
    if kind.startswith("merge"):
        return _decide_merge(root, sid, cwd, kind, info, live, now, cmd)
    if kind == "push_other" and live:
        return {"decision": "deny", "reason": _exact_form_reason(live, info)}
    if kind in ("push_other", "alias"):
        return {"decision": "ask", "reason": f"fleetdeck: {info}. A grant can't cover this form; approve it here if intended."}
    params = info
    top = git_toplevel(cwd)
    url = remote_push_url(top, params["remote"]) if top else None
    digest = url_digest(url) if url else None

    def matches(r: dict) -> bool:
        p = r.get("params") or {}
        return (r.get("action") == GIT_PUSH and r.get("session_id") == sid and p.get("force") is False
                and p.get("remote") == params["remote"] and p.get("branch") == params["branch"]
                and top is not None and r.get("repo") == top and digest is not None and p.get("remote_url_sha256") == digest)

    rec = claim(root, sid, matches, now) if sid else None
    base = {"remote": params["remote"], "branch": params["branch"]}
    if rec:
        return {"decision": "allow", "grant_id": rec["grant_id"], **base,
                "reason": f"fleetdeck: one-time grant {rec['grant_id'][:8]} for git push {params['remote']} {params['branch']}"}
    if not live:
        why = "no live grant for this window"
    elif top is None:
        why = "not inside a git repository"
    elif url is None:
        why = f"remote {params['remote']!r} not found"
    else:
        why = "the live grant is for another repository, remote, URL or branch"
    return {"decision": "ask", **base, "reason": f"fleetdeck: {why}. Approve here, or have the owner grant it with grant_action."}


def _plain_merge(cmd: str) -> bool:
    """A single `git merge …` with no shell syntax and nothing before `merge`: it merges into the branch checked out
    in the hook's cwd (whatever its options)."""
    if any(c in _UNSAFE_CHARS for c in cmd):
        return False
    try:
        words = shlex.split(cmd)
    except ValueError:
        return False
    return words[:2] == ["git", "merge"]


def _decide_merge(root, sid, cwd, kind: str, info, live: list[dict], now, cmd: str = "") -> dict | None:
    """docs/grant-action.md §12.4. Without a live merge grant: a merge into a protected branch (or one whose target
    can't be told) is asked; any other merge gets no decision (the window's normal rules). With one, other forms are
    denied with the exact form."""
    if not live:
        into = current_branch(git_toplevel(cwd)) if kind == "merge" or _plain_merge(cmd) else None
        if into is not None and into not in read_protected(root):
            return None
        why = (f"merging into protected branch {into} needs the owner's approval" if into else
               "can't tell which branch this merge goes into" + (f" ({info})" if kind == "merge_other" else ""))
        return {"decision": "ask", "action": GIT_MERGE, "into": into,
                **({"source": info["source"]} if kind == "merge" else {}),
                "reason": f"fleetdeck: {why} (no live merge grant for this window). Approve here if intended, or have "
                          "the owner grant it with grant_action."}
    if kind == "merge_other":
        return {"decision": "deny", "action": GIT_MERGE, "reason": _exact_form_reason(live, info)}
    source = info["source"]
    top = git_toplevel(cwd)
    head = current_branch(top)
    tip = branch_tip(top, source)

    def matches(r: dict) -> bool:
        p = r.get("params") or {}
        return (r.get("action") == GIT_MERGE and r.get("session_id") == sid and p.get("source") == source
                and top is not None and r.get("repo") == top and head is not None and p.get("into") == head
                and tip is not None and p.get("source_sha") == tip)

    rec = claim(root, sid, matches, now) if sid else None
    base = {"action": GIT_MERGE, "source": source, "into": head}
    if rec:
        return {"decision": "allow", "grant_id": rec["grant_id"], **base,
                "reason": f"fleetdeck: one-time grant {rec['grant_id'][:8]} for git merge {source} into {head} "
                          f"(at {tip[:8]})"}
    same = [g for g in live if (g.get("params") or {}).get("source") == source and g.get("repo") == top]
    if same and tip is not None and (same[0].get("params") or {}).get("source_sha") == tip:
        into = (same[0].get("params") or {}).get("into")
        # right merge, wrong branch checked out: nothing new for the owner to judge — say how to retry
        return {"decision": "deny", **base, "reason": (
            f"fleetdeck: not run — the window is on {head or 'no branch (detached HEAD)'}, but the one-time grant is "
            f"for merging {source} into {into}. This is not the owner refusing the merge. Switch to {into} first "
            f"(`git switch {into}`; approve it in the window if asked), then run exactly "
            f"`{grant_command(same[0])}` as its own command.")}
    if top is None:
        why = "not inside a git repository"
    elif same and tip is None:
        why = f"{source} doesn't resolve to one local branch (missing, or a tag of the same name)"
    elif same:
        why = (f"{source} moved since the owner approved it (now {tip[:8]}, approved "
               f"{str((same[0].get('params') or {}).get('source_sha'))[:8]})")
    else:
        why = "the live merge grant is for another source branch or repository"
    return {"decision": "ask", **base, "reason": f"fleetdeck: {why}. Approve here, or have the owner grant it again "
                                                 "with grant_action."}


def hook_main(argv: list[str] | None = None, stdin=None, stdout=None) -> int:
    ap = argparse.ArgumentParser(prog=HOOK_PROGRAM, description="fleetdeck grant hook (Claude Code PreToolUse)")
    ap.add_argument("--state", help="fleetdeck's state folder, when the server uses FLEETDECK_STATE")
    args = ap.parse_args(argv)
    out = stdout or sys.stdout
    try:
        root = Path(os.path.expanduser(args.state)) if args.state else default_state_root()
        data = json.load(stdin or sys.stdin)
        if not isinstance(data, dict) or data.get("tool_name") != "Bash":
            return 0
        cmd = str((data.get("tool_input") or {}).get("command") or "")
        sid = data.get("session_id") if isinstance(data.get("session_id"), str) else None
        d = decide(root, sid, data.get("cwd"), cmd)
        if d is None:
            return 0
        log_event(root, {"session_id": sid, "decision": d["decision"], "grant_id": d.get("grant_id"),
                         "action": d.get("action", GIT_PUSH), "remote": d.get("remote"), "branch": d.get("branch"),
                         **({"source": d.get("source"), "into": d.get("into")} if d.get("action") == GIT_MERGE else {}),
                         "reason": d["reason"]})
        if d["decision"] in ("allow", "deny"):
            audit.append(root, {"event": "grant_used" if d["decision"] == "allow" else "grant_denied",
                                "kind": "grant", "action": d.get("action", GIT_PUSH),
                                "window": {"session_id": sid, "cwd": data.get("cwd")}, "grant_id": d.get("grant_id"),
                                "target": {k: d.get(k) for k in ("remote", "branch", "source", "into")}})
        out.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": d["decision"],
                                                     "permissionDecisionReason": d["reason"]}}) + "\n")
        return 0
    except Exception as e:  # noqa: BLE001 — fail closed: exit 2 blocks the call (and onFailure: block covers crashes)
        print(f"{HOOK_PROGRAM}: {type(e).__name__}: {e}", file=sys.stderr)
        return 2


def main() -> None:
    sys.exit(hook_main())


if __name__ == "__main__":
    main()
