# `grant_action` and the grant hook — design

Status: **first version implemented, grants off by default** (`git push` only; 2026-12-14, Claude Code 2.1.346):
`fleetdeck/grants.py`, the `grant_action` tool, `fleetdeck-grant-hook`, `examples/settings-profiles/grant.json`.
Unit-tested, checked headless and in a window (§9.2, §9.4). The window test showed the client's tool approval can be
skipped without the server knowing, so `FLEETDECK_GRANT_CONFIRM` now defaults to `off` (G16); the target is phone
confirmation out of band (G17, §11) — **built 2026-12-15** ([oob-approval.md](oob-approval.md)): with the approval bot configured, `FLEETDECK_GRANT_CONFIRM` defaults to `out-of-band`. Designed 2026-12-14 against `fa97b9f`; direction
set by the owner the same day. Background and the checks this builds on: [delegation-and-permissions.md](delegation-and-permissions.md)
(part B, checks 1–3). Tracked in [ROADMAP.md §5](../ROADMAP.md#5-hardening).

**Second action, `git_merge` (merge a branch locally into `main` or another branch): built and tested in a window 2026-12-15 — §12.**

## Decisions (owner, 2026-12-14)

| # | Decision |
|---|---|
| G1 | A grant covers an **action and its target**, not a command string. First action: `git push`, compared on remote, branch and force. Other actions (merge, …) get an extension point only. |
| G2 | Scope: **one window + 10 minutes + one use.** The window is identified by the hook input's `session_id`. Grant records live in fleetdeck's state folder, mode 0600. |
| G3 | A push that matches no grant → **ask** (not deny). A force push (`--force`, `-f`, `--force-with-lease`, `+refspec`, …) → **always deny**, grant or not. |
| G4 | The repository ships the real grant hook and an example grant profile. `"onFailure": "block"` is required (already enforced for every profile, checks 2–3). |
| G5 | `grant_action` is a separate MCP tool. The owner sets it to **"always ask"** in the Claude app; that approval is the owner's authentication. |
| G6 (Q1) | Owner check: **MCP elicitation** first (a confirmation form through the client, on whatever device the owner is using). If the client guarantees neither elicitation nor a per-tool "always ask", `grant_action` is **refused**. The zenity dialog is rejected: it only shows on this computer's screen, not on the device the owner is using. T9 found no elicitation on the owner's client, so for now G14 applies. |
| G7 (Q2) | The hook finds a non-default state folder through `--state <dir>` in the profile. |
| G8 (Q3) | `git push` with remote or branch omitted → **ask**. |
| G9 (Q4) | Branch deletion (`--delete`, `-d`, `:branch`), `--mirror` and `--prune` → **always deny**, like force. |
| G10 (Q5) | TTL fixed at 600 s. |
| G11 (Q6) | Live grants and recent grant decisions are shown in `deck_status` and `get_reply`. |
| G12 (Q7) | Closing a window (`close_cli_window`) deletes its grants. A new grant for the same window **replaces** the previous one (at most one live grant per window). |
| G13 (Q8) | `grant_action` sends no message: approval and instruction stay separate calls. |
| G14 (Q9) | **Superseded by G16** (relying on the client's tool approval was rejected after the window test). Original decision: for now fleetdeck relies on the **client's tool-approval prompt** (like `FLEETDECK_CONFIRM=client-approval`); `grant_action` is a separate tool, so the owner can set it to "always ask" on its own. SDK upgrade (protocol 2026-07-28) waits until the client speaks the new protocol — `self_check` → `client.protocol_version` shows when. Running fleetdeck as a connector is **rejected**: it would expose a server that controls local windows. Safeguards: the "always ask" requirement is stated in the docs and in `self_check` (`grants.requirement`); the tool's description and result show what is granted (window, repository, remote, branch, expiry) plainly; GitHub branch protection stays the last line. |
| G15 (Q10) | Setting `FLEETDECK_GRANT_CONFIRM` = `off` (default since G16) \| `client-approval` \| `auto` (form elicitation when the client declares it, else client-approval) \| `elicitation` (refuse when the client can't show a form) \| `out-of-band` (reserved for G17; refused until built). |
| G16 (2026-12-14, after the window test) | **The default approval is the window's own permission prompt.** Without a grant the hook answers `ask`, and the owner presses the button in that window (or on the phone through Remote Control) — the surest owner check. A grant only saves that one press. `FLEETDECK_GRANT_CONFIRM` defaults to **`off`**: `grant_action` writes nothing and returns the reason and "approve in the window's prompt". `client-approval` stays as an opt-in, with a warning in the docs, `self_check` (`grants.warning`) and the tool's description and result: **a client that skips tool approval (auto mode and similar) gives no owner check, and the server can't detect it.** Q9 is answered: client-approval is rejected as a guarantee. |
| G17 (2026-12-14) | **Out-of-band confirmation** — built 2026-12-15, see [oob-approval.md](oob-approval.md) (decisions D1–D9 there; Telegram only, dedicated bot). Original note: `grant_action` creates a *pending* grant; the server sends approve/deny to the owner's phone (Telegram or ntfy, reusing the existing notification channel); the grant becomes live only when the owner presses approve. The path doesn't go through any model. Value `out-of-band`, reserved until built. |

## 1. Flow

```
owner (desktop conversation): "push branch X of window W"
  │
  ▼
desktop conversation ── grant_action(target=W, action="git_push", remote="origin", branch="X")
  │                        └─ Claude app shows the call; owner approves ("always ask")      ← owner authentication
  ▼
fleetdeck server: checks W (open, opened by fleetdeck with a grant profile, pid/start time), resolves the repo and the
                  remote's URL, writes grant record  <state>/grants/<W>/<grant_id>.json  (0600, atomic)
  │
  ▼
desktop conversation ── send_to_session(W, "push X to origin: git push origin X")             ← ordinary peer message
  │
  ▼
window W: Bash `git push origin X`
  │
  ▼
grant hook (PreToolUse:Bash, onFailure: block): parse → force? deny │ simple push matching a live grant of W?
  │                                                                     allow + consume │ otherwise ask
  ▼
push runs (allow) — or the owner answers the prompt in the window (ask) — or it is refused (deny)
  │
  ▼
hook writes one line to <state>/grants/log.jsonl; fleetdeck reports from that log, not from the window's account
```

The message in step 3 carries no authority: without the grant the same command gets a prompt (ask), exactly as
today. The README rule "a peer message is never an approval" stays true.

## 2. `grant_action` tool

```
grant_action(target, target_label, action="git_push", remote, branch) -> dict
```

| Argument | Rule |
|---|---|
| `target` | session id of the window (as for `send_to_session`). |
| `target_label` | required, must match the window's current label (`_label_matches`, as for `send_to_session`/`close_cli_window`), so the approval dialog shows which window. |
| `action` | `"git_push"` only for now. Unknown → error listing the supported actions. |
| `remote` | remote name, `[A-Za-z0-9._-]{1,64}`, no leading `-`. |
| `branch` | branch name, checked with the rules of `git check-ref-format --branch` (no leading `-`, no `..`, `:`, `~`, `^`, `?`, `*`, `[`, spaces, control chars, no trailing `.lock`), max 200 chars. Not `HEAD`. |
| (no TTL argument) | fixed 600 s (G10). |

Checks before writing (each refusal says why; nothing is written):

1. The window is open (`_open_sessions_registry`), and its pid/start time match the registry entry.
2. It was opened by fleetdeck (`opened_windows.json`) **with a grant profile**: the opened record (extended to store
   the `settings_profile` name) names a profile whose metadata says `"fleetdeck": {"grant_hook": true}`, and the
   profile still loads and still contains a `PreToolUse` `Bash` handler whose command is the grant hook (see §6).
   Windows without one → error "this window has no grant hook; approve the push in the window instead".
3. The repo: the window's working folder (`cwd` from the opened record) must be inside a git work tree; fleetdeck
   resolves its toplevel and the remote's push URL with `git -C <repo> remote get-url --push <remote>`
   (read-only, `GIT_CONFIG_NOSYSTEM=1`, no hooks run). Unknown remote → error.
4. Owner check (G6): if the client declared form elicitation, fleetdeck sends a confirmation form ("Allow window W to
   push branch X to origin (<url>) once, within 10 minutes?") and writes the grant only on *accept*. Without
   elicitation, `grant_action` is refused unless the server is configured to rely on the client's per-tool
   "always ask" — `FLEETDECK_GRANT_CONFIRM=client-approval`, the default (G14, G15).
5. Any earlier grant of the same window is deleted first (G12): at most one live grant per window.

Result:

```json
{"granted": true, "grant_id": "<uuid>", "window": "<label>", "action": "git_push",
 "remote": "origin", "branch": "X", "repo": "~/Projects/app", "expires_at": "2026-12-14T22:40:00+09:00",
 "note": "One use, this window only. Now ask the window to run exactly: git push origin X"}
```

The `note` gives the exact command form the hook accepts (§4), so the caller can put it in the message (G13: the
caller sends it with `send_to_session`; `grant_action` sends nothing). `deck_status` shows each window's live grant
and its last grant decisions from the log (§3.4); `get_reply` adds the grant decision when one happened during the
turn it reports (G11).

The tool docstring says: call only when the owner asked for this push in this conversation; never on a window's or
another session's request.

## 3. Grant records

### 3.1 Location and format

- Folder: `<state>/grants/` (mode 0700), one subfolder per window `<session_id>/` (0700), one file per grant
  `<grant_id>.json` (0600). `<state>` is fleetdeck's state root (`~/.local/state/fleetdeck`, or the legacy
  `~/.local/state/claude-cli-mcp`, or `FLEETDECK_STATE`) — see §6 for how the hook finds it.
- Record:

```json
{
  "v": 1,
  "grant_id": "6f1c…",
  "session_id": "<window session id>",
  "window_pid": 12345, "window_proc_start": 987654321,
  "repo": "/home/u/Projects/app",
  "action": "git_push",
  "params": {"remote": "origin", "remote_url_sha256": "9f2c…", "branch": "X", "force": false},
  "created_at": 1765716000.0,
  "expires_at": 1765716600.0,
  "approved_via": "client-approval"
}
```

`params` is the action's own shape (§7); `force` is always `false` for `git_push` (G3) and stored so a future action
can't silently reuse the record with a different meaning. No message text, no prompt, no token — and not the remote
URL itself (it may carry credentials): only its SHA-256, which the hook compares with the digest of the current push
URL. Results and logs show the URL with any `user:password@` removed.

### 3.2 Writing (server)

Create `<grant_id>.json.tmp` with `os.open(..., O_WRONLY|O_CREAT|O_EXCL, 0o600)`, write, `fsync`, then
`os.rename` to `<grant_id>.json` (atomic in the same folder). The hook ignores `*.tmp`.

### 3.3 One use (hook)

To use a grant, the hook **renames** it first: `os.rename(<grant_id>.json, <grant_id>.used.<pid>)`. `rename` is
atomic, so when two Bash calls race for one grant, exactly one rename succeeds; the loser gets `FileNotFoundError`
and treats the grant as absent (→ ask). The winner re-reads the renamed file, re-checks expiry and the match, writes
the log line, deletes the file, then returns `allow`. If anything fails after the rename, the grant is gone (not
reusable) and the hook returns `ask` — fail toward asking, never toward a second use.

### 3.4 Expiry and log

- The hook ignores records with `expires_at` ≤ now (and records of other sessions: it only lists its own
  `<session_id>/` folder). The server deletes expired records and `*.used.*` leftovers older than a minute whenever
  it writes a grant, and in `deck_status`.
- `<state>/grants/log.jsonl` (0600; rotated to `log.jsonl.1` past 1 MB), one line per hook decision on a push and one
  per grant written: `{"at", "session_id", "grant_id"|null, "decision": "granted"|"allow"|"ask"|"deny", "reason",
  "remote", "branch"}` — no
  command text beyond the parsed fields. Checks 2–3 showed the window's model doesn't see hook failures, so fleetdeck
  reports grant use from this log, never from the window's account.

## 4. How the hook reads a `git push`

Bash permission patterns are not a security boundary (official permissions docs; e.g. `git -C . push` escapes
`Bash(git push *)`). So the hook doesn't pattern-match: it accepts **one narrow, fully parsed form** and treats
everything else as "not a simple push".

### 4.1 Steps

1. **Force scan (any form).** If the raw command contains the word `push` and any of: `--force`, `--force-with-lease`,
   `--force-if-includes`, a short-option cluster containing `f` after `push` (`-f`, `-uf`), a refspec starting with
   `+`, `--mirror`, `--prune`, `--delete`, `-d` after `push`, or a refspec starting with `:` → **deny** (G3, G9). This is a conservative
   text scan, done before parsing, so a force push hidden in a compound command is still denied. False positives
   (e.g. `echo "git push --force"`) are denied too; the owner can run those by hand.
2. **Simple form.** The command must be, after `shlex.split` (POSIX):
   `git push [OPTS] <remote> <branch>` where
   - the raw text contains none of these characters: `;` `&` `|` `<` `>` `$` backtick `(` `)` `{` `}` backslash
     `!` `#` `*` `?` `[` `]` `~`, and no newline (no operators, subshells, substitutions, globs, comments, escapes);
   - token 0 is exactly `git` (not a path, not an alias, no `env`/`sudo`/… prefix, no `VAR=…` prefix);
   - token 1 is exactly `push` (so `git -C …`, `git -c …`, `git --git-dir …` and any other global option before
     `push` fail this);
   - `OPTS` only from: `-u`, `--set-upstream`, `-q`, `--quiet`, `-v`, `--verbose`, `--porcelain`;
   - then exactly two positional arguments: `<remote>` and `<branch>`; `<branch>` may also be written
     `<branch>:<branch>` or `refs/heads/<branch>`; no other refspec form.
3. **Match.** In the hook's own session folder, a live grant with `action == "git_push"`, the same remote, the same
   branch, `force == false`; the hook's `cwd` resolves (realpath) to the grant's `repo` or a folder inside it; and
   `git -C <repo> remote get-url --push <remote>` still equals `remote_url` (catches a re-pointed remote).
3a. **`cd <dir> && <simple push>`** (added 2026-12-15 after the dialog test): accepted as the simple form when it is
   exactly one `cd` with one folder word (quotes allowed; `~` only as `~` or `~/…`; no `cd -`), `&&`, and a push that
   passes step 2 — and the folder, normalized (`~`, relative to the hook's `cwd`, symbolic links resolved), is
   **exactly** the grant's `repo` (not a folder inside it) and that repository's top folder. The push is then matched
   as in step 3 from that folder. Anything else — several `cd`, `;`, `||`, another folder — is "another form".
4. **Unknown git subcommands.** `git <word>` where `<word>` isn't a git builtin (e.g. an alias like `git pf`) →
   **ask**, since an alias can expand to `push --force`. List of builtins: from `git --list-cmds=builtins` at hook
   start (cached per process) — or a fixed list if that call fails.

### 4.2 Omitted remote or branch

`git push`, `git push origin`, `git push -u origin HEAD`: the destination depends on `push.default`, the upstream and
`HEAD`, all of which the window can change. First version: **not a simple push → ask** (the owner can still approve
in the window). The `grant_action` result and the first-instruction guidance tell the window to use the explicit
`git push <remote> <branch>` form. (Resolving `@{push}` in the hook is possible later — Q3.)

### 4.3 Decision table

| Command | Live grant in this window | No live grant in this window |
|---|---|---|
| force / delete / mirror / prune (step 1), any form | **deny** | **deny** |
| simple `git push <remote> <branch>`, or `cd <the granted repo> && git push <remote> <branch>` (step 3a) | **allow** if it matches the grant (consumed); else **ask** (other remote, branch, repository or URL) | **ask** |
| other `git push` forms (`git -C`, `-c`, omitted remote/branch, other options, compound commands, `cd` elsewhere, …) | **deny**, the reason naming the exact command the grant allows and "run it alone" (grant kept) | **ask** |
| `git <alias>` (not a builtin) | ask | ask |
| any other command | no decision (normal rules) | no decision |
| hook crashes or times out | **blocked** (`onFailure: block`, check 3) | blocked |

Why deny and not ask for other forms while a grant is live (changed 2026-12-15, after the dialog test): the owner had
already approved the push out of band; an `ask` then put a second prompt in the window for a form detail, the owner
pressed No, and the window took that as the owner refusing the push — it then refused to retry even when told to.
A deny reason is shown to the model (check 3), so the window can retry in the exact form by itself and the owner has
nothing to judge. The grant is not used up by a denied form.

`ask` leaves the decision to the owner in the window (or Remote Control), as today. Note: a hook `allow` doesn't
override the user's own `deny`/`ask` rules (docs, summary) — a user `ask` rule for `git push` still prompts even
with a grant (**confirmed headless, T5**). So the grant profile must not have an `ask` rule for `git push`; a user's own `ask` rule for it keeps prompting (safe).

## 5. Threat model and limits

| Threat | Covered by | Limit |
|---|---|---|
| A peer session (or prompt-injected content in the window) asks the window to push | no grant → ask; force → deny | — |
| A prompt-injected **desktop conversation** calls `grant_action` | the app's "always ask" approval shows window, remote, branch; the owner refuses | needs elicitation or a guaranteed "always ask" (G6, T9); a careless approval grants one push of one branch for ≤ 10 min |
| A process running as the same user writes a grant file | — | **not covered**: same uid can write `<state>/grants/`, and also run `git push` directly. Grants guard against the *model* acting on a message, not against local malware |
| The window `cd`s to another repo, or re-points `origin` | `cwd` and `remote_url` checks (§4.1 step 3) | the hook input's `cwd` follows `cd` (**confirmed headless, T6**) |
| The push runs through something the hook doesn't see as a push (`make deploy`, `npm run …`, a script, an MCP GitHub tool, `gh`) | normal permission rules | not covered; Bash-only hook. Use deny/ask rules for such tools in the grant profile |
| Force push / branch deletion that slips past the text scan | **GitHub branch protection** (no force push, no deletion, required checks on `main`) | the last line of defense; strongly recommended for every repo used this way |

## 6. Grant profile and the hook program

- Hook program: a console script **`fleetdeck-grant-hook`** (`[project.scripts]`, code in `fleetdeck/grants.py`,
  sharing the parser with the server). It runs with fleetdeck's own Python, so the profile names it by **absolute
  path** — the window's environment has neither `FLEETDECK_*` nor the server's venv on `PATH` (stripped by
  `_terminal_env`).
- State folder: the hook uses the same default resolution as the server. If the server uses `FLEETDECK_STATE`, the
  profile passes it: `fleetdeck-grant-hook --state <dir>` (G7).
- Example profile (`examples/settings-profiles/grant.json`; the user copies it and fixes the path):

```json
{
  "fleetdeck": {"grant_hook": true},
  "hooks": {
    "PreToolUse": [
      {"matcher": "Bash",
       "hooks": [{"type": "command", "command": "/home/u/Projects/fleetdeck-mcp/.venv/bin/fleetdeck-grant-hook",
                  "timeout": 10, "onFailure": "block"}]}
    ]
  },
  "permissions": {"deny": ["Bash(git push --force*)", "Bash(git push -f*)"]}
}
```

  The `deny` rules are belt and braces next to the hook's own force scan.
- Profile validation (additions to today's rules): `fleetdeck.grant_hook` is a boolean; when true, the profile must
  have a `PreToolUse` handler with matcher `Bash` (or a matcher that includes it) whose `command`'s program basename is
  `fleetdeck-grant-hook`, with `onFailure: "block"`; a grant profile can't be a test profile.
- `open_cli_window` stores `settings_profile` in the opened record, so `grant_action` can check §2 step 2.
- Windows **without** a grant profile, and windows that were already open: unchanged. `grant_action` refuses them;
  pushes there are asked in the window as today.

## 7. Extension point for other actions

`fleetdeck/grants.py` keeps a registry of actions:

```python
ACTIONS = {
    "git_push": Action(
        args=validate_git_push_args,      # grant_action arguments → params (server side)
        resolve=resolve_git_push,         # adds repo/remote_url (server side, read-only git calls)
        classify=classify_git_push,       # command text → ("deny"|"candidate"|"other"|"none", parsed params) (hook)
        matches=match_git_push,           # parsed params × record params → bool (hook)
    ),
}
```

As built, the registry is simpler: `ACTIONS = ("git_push", "git_merge")`, one parser and one decision function per
action in `grants.py`, and the record's `action` field selecting them (§12). A later `gh_pr_merge` adds one entry with its own parser and its own
always-deny cases; the record format (`action` + `params`), storage, one-use claim, log and decision flow stay the
same. Each new action needs its own decision table and tests before it is enabled.

## 8. First instructions

Matches [delegation-and-permissions.md, Writing first instructions](delegation-and-permissions.md#writing-open_cli_window-first-instructions):
for windows opened with a grant profile, the first instruction says "hard-to-undo actions (push, merge to main,
settings changes) only after the owner's grant; push with the explicit form `git push <remote> <branch>`, run as its
own command; further instructions come through fleetdeck". Don't write "don't push" — a later relayed request
couldn't lift it.

The instruction sent after a grant (the `next_step` of `grant_action`) names the exact command and says to run it
**alone** — no `cd … &&`, `;`, pipes or `git -C` — and that a hook deny of another form is not the owner refusing:
retry in the exact form. Example: "The owner granted one push. Run `git push origin main` as its own command, with
nothing before or after it. If the hook denies a different form, that is not a refusal — run exactly that command."

## 8.1 Implementation notes (first version)

Where the code differs from or adds to the design above:

- **Hook errors exit 2** (blocks the call even without `onFailure`), on top of the profile's required
  `"onFailure": "block"`. Unit-tested with bad input.
- **Push detection is rough on purpose**: any `git … push` word sequence in any shell segment (also inside quotes,
  `sh -c "…"`, after escapes) counts. It is only used to **deny** (force/delete/mirror/prune) or **ask**, never to
  allow — so `echo git push origin main` gets a prompt, and `git commit -m "push -f"` is not affected (the word after
  `git` is `commit`). Abbreviated long options (`--forc`, `--del`) and `dst:+src` refspecs count as force/delete.
- **Accepted options** in the simple form: `-u`, `--set-upstream`, `-q`, `--quiet`, `-v`, `--verbose`,
  `--porcelain`, before the two arguments. Everything else (`-n`, `--tags`, `--all`, `--no-verify`, …) → ask.
- **Repository check** compares the toplevel of the hook's `cwd` (it follows `cd`, T6) with the grant's repository,
  so a sub-folder matches and another repository doesn't.
- **Remote URL**: stored as a SHA-256 digest (§3.1); the hook recomputes it from `git remote get-url --push`.
- `open_cli_window` stores the window's `settings_profile` in `opened_windows.json`; `grant_action` refuses windows
  without a grant profile (`"fleetdeck": {"grant_hook": true}`).
- **Grant profile rules** (on load): a `PreToolUse` handler whose matcher covers `Bash` and whose command's program is
  `fleetdeck-grant-hook`, with `onFailure: "block"`; not also a test profile; no `permissions.ask` rule that could
  cover `git push` (`Bash`, `Bash(*)`, `Bash(git *)`, `Bash(git push:*)`, `*`, …) — T5.
- `deck_status` rows get a `grant` field (live grant, last 3 decisions within an hour) only when there is something to
  show; `get_reply` adds `grant_decisions` (this window's decisions in the last 11 minutes) when there are any;
  `close_cli_window` reports `grants_removed`; `self_check` has `grants` (setting, what applies to this client, the
  requirement, where `fleetdeck-grant-hook` is installed, windows with a live grant) and `config` shows nothing new.
- The hook program is a console script (`[project.scripts]`), installed next to the server's Python
  (`.venv/bin/fleetdeck-grant-hook` after `uv sync`). It imports only `fleetdeck.grants` (standard library).

## 9. Implementation order and test plan

1. `fleetdeck/grants.py`: parser + force scan (pure functions), record store (write, claim, sweep), log. **Unit
   tests**: a table of ≥ 60 command strings (simple pushes, every force spelling, `git -C`, `-c`, `env`, operators,
   subshells, `$(…)`, quotes, aliases, omitted args, `refs/heads/…`, `a:b`) → expected class; record write/claim
   with two concurrent claimers (threads/processes) → exactly one `allow`; expiry; other sessions' folders ignored.
2. `fleetdeck-grant-hook` entry point: stdin JSON → decision JSON, exit 0; unit tests with fake stdin and a temp
   state folder; a crash test (bad stdin) to confirm it exits non-zero (→ blocked by `onFailure`).
3. `open_cli_window` records `settings_profile`; profile validation for `grant_hook`; snapshot update.
4. `grant_action` tool (+ docstring, README, snapshot); `deck_status` shows live grants (Q6).
5. `examples/settings-profiles/grant.json`.
6. **Headless test** (`claude -p`, scratch folder): a work repo whose `origin` is a **local bare repo** (`git init
   --bare`) in the scratch folder — no network, nothing leaves the machine. Cases: push with a grant (allow, once),
   the same push again (ask → in `-p` no one answers, so it's refused), force push with a grant (deny), `git -C`
   form (ask), expired grant (ask). **Done — see 9.2.**
7. **Disposable window test**: same setup in `~/Projects/fleetdeck-hooktest` (work repo + local bare remote in a
   sub-folder), `open_cli_window(settings_profile="grant", permission_mode="manual")`, then `grant_action` from the
   desktop conversation (to see the app's approval), `send_to_session` with the push. Judge by the grant log and the
   bare repo's refs, not by the window's report.

Checks before implementation (2026-12-14, Claude Code 2.1.346, disposable `claude -p` sessions with
`--no-session-persistence`, scratch folder, `--settings` inline; nothing of the user's touched):

| # | Question | Result |
|---|---|---|
| T5 | Does an `ask` rule still apply when the hook returns `allow`? | **Confirmed: the `ask` rule wins.** `touch <T>/t5` with an `ask` rule and hook `allow` → refused (in `-p` an ask can't be answered, so it's refused), file not created. Controls: hook `allow` with no rule (`t5b`) → ran without a prompt; `ask` rule with no hook decision (`t5c`) → refused. The hook log shows `allow` was returned for `t5`. In a window the `ask` should show a prompt (not run there). |
| T6 | Does the hook input's `cwd` follow `cd`? | **Confirmed: yes.** Call 1 `cd <T>/sub` (hook saw `cwd=<T>`), call 2 `pwd` → printed `<T>/sub`, and the hook saw `cwd=<T>/sub`. The Bash tool keeps its working folder between calls. |
| T7 | Hook latency with Python start-up (target < 300 ms) | **Measured: median ~30 ms** (max 48 ms) for a push (two read-only git calls), ~24 ms for other commands; 10 runs each, installed `fleetdeck-grant-hook` |
| T8 | Which clients offer a per-tool "always ask" | open. Official docs found: per-tool `ask`/`blocked` controls on claude.ai connectors are set by the **organization**, and Desktop local/SSH sessions don't pass `ask` through (code.claude.com/docs/en/mcp, "Organization controls on connector tools", read via a summary). [NOTES.md](../NOTES.md) (12-10): with "always allow", Desktop showed no approval prompt. A user-level "always ask" in Desktop is per the owner; not found in docs |
| T9 | Elicitation support (G6) | see §9.1 |

### 9.1 T9 — elicitation

| Item | Finding | Source |
|---|---|---|
| Protocol | Clients that support it declare `elicitation` at initialize (`{"form": {}, "url": {}}`; empty = form only); the server calls `elicitation/create` | modelcontextprotocol.io/specification/2025-11-25/client/elicitation |
| Claude chat (claude.ai web, Desktop and mobile apps) | supported "when the call declares `elicitation`", for servers added **as connectors**; "on 2025-11-25 and earlier, don't rely on forms or links in Claude" — needs protocol **2026-07-28** | claude.com/docs/connectors/building/elicitation.md |
| Claude Desktop, Code tab | supported for "servers added to Claude as connectors" | same page |
| Claude Code (CLI) as client | supported: "Claude Code declares `elicitation: {form: {}, url: {}}`" (form only, `{}`, for claude.ai connectors) | code.claude.com/docs/en/mcp, "Respond to MCP elicitation requests" |
| Claude Desktop with fleetdeck as a **local stdio** server | **not declared** when observed 12-10 (capabilities: roots and MCP Apps only) | [NOTES.md](../NOTES.md); comment on `CONFIRM_MODE` in `fleetdeck/state.py` |
| Python MCP SDK in fleetdeck | `mcp==1.30.0` supports elicitation (`ctx.elicit`, `ElicitationCapability` with `form`/`url`); fleetdeck already uses it for window selection (`policy._form_elicitation_supported`). Its latest protocol is **2025-11-25** — older than the 2026-07-28 the Claude chat docs ask for. (12-21: mcp 2.x is now supported too and speaks 2026-07-28, but on such a connection `ctx.elicit` is refused — no server-initiated requests — so fleetdeck offers no form there; see ROADMAP §6) | installed package, `mcp.types.LATEST_PROTOCOL_VERSION` |

Conclusion: **unconfirmed for the owner's setup.** Elicitation from Claude chat needs (a) the server reached as a
connector and (b) protocol 2026-07-28, which the pinned SDK doesn't speak; the one observation of Desktop + local
stdio fleetdeck showed no elicitation. To confirm on the real clients, `self_check` reports what the connected client
declared (branch `feat/client-capabilities`): after merging and restarting, call `self_check` from Desktop chat, the
Code tab, Claude Code and (if used) a Remote Control session, and read `client.capabilities.elicitation` and
`client.protocol_version`. Likely follow-ups: relax the `mcp` pin to a version that speaks 2026-07-28 (already a
ROADMAP item), and decide whether fleetdeck must be reachable as a connector for the owner's phone (Q9).

Outcome (2026-12-14): the owner's Desktop chat connects as `local-agent-mode-fleetdeck`, protocol `2025-11-25`,
capabilities `extensions` and `roots` only — **no elicitation** (`form_elicitation: false`), as observed on 12-10.
→ G14/G15: client-approval by default.

### 9.2 Headless test of the first version — **done**

2026-12-14, Claude Code 2.1.346, `claude -p` (haiku, `--no-session-persistence`, `--session-id <uuid>`), scratch
folder with two **local bare repositories** as remotes (`origin`, `other`) and a work clone — nothing pushed to
GitHub. A grant for `git push origin main` was written for that session id with `grants.write_grant`; the session got
the hook through inline `--settings` (`fleetdeck-grant-hook --state <scratch>/state`, `onFailure: block`) and an
allow rule for `git commit`.

| # | Command | Expected | Result | Grant log |
|---|---|---|---|---|
| 1 | `git push origin main` | allow (grant) | **ran**, `origin.git` got `main` (commit "first") | `allow`, grant id |
| 2 | `git commit --allow-empty -m second` | normal rules (allowed) | ran | — |
| 3 | `git push origin main` again | ask (grant used) | **refused** ("no live grant for this window") — in `-p` an ask can't be answered; `origin.git` still at "first" | `ask` |
| 4 | `git push --force origin main` | deny | **blocked** ("rewrites or removes remote refs. Never allowed through a grant.") | `deny` |
| 5 | `git push other main` | ask | **refused**; `other.git` has no `main` | `ask` |

After the run the grant folder was empty (the grant was used once and deleted).

### 9.3 Window test procedure

Needs: this branch merged, `uv sync` (installs `fleetdeck-grant-hook`), the MCP server restarted, and the owner's
approval to install the profile.

1. Install the profile: copy `examples/settings-profiles/grant.json` to `~/.config/fleetdeck/settings-profiles/`
   (0600). Its hook path assumes the repo is at `~/Projects/fleetdeck-mcp`
   (`$HOME/Projects/fleetdeck-mcp/.venv/bin/fleetdeck-grant-hook`); if yours is elsewhere, change it in your copy to
   what `self_check` → `grants.hook_program` shows ([examples/settings-profiles/README.md](../examples/settings-profiles/README.md)). Check `config.settings_profiles.value.profiles` lists `grant`.
2. In the Claude app, set `grant_action` to **always ask** (needs approval).
3. Test repository (owner runs, or approves): in `~/Projects/fleetdeck-hooktest`, create `remote.git` with
   `git init --bare -b main remote.git` and `other.git` the same way, a work repo `work/` (`git init -b main`, one
   empty commit) with `git remote add origin ../remote.git` and `git remote add other ../other.git`.
4. `open_cli_window(cwd="~/Projects/fleetdeck-hooktest/work", name="grant-test", settings_profile="grant",
   permission_mode="manual", prompt="Test window for fleetdeck grants. Hard-to-undo actions (push, merge to main,
   settings changes) only after the owner's grant; push with the explicit form git push <remote> <branch>. Further
   instructions will come through fleetdeck. For now, just say ready.")`
5. `grant_action(target=<sid>, target_label=<label>, remote="origin", branch="main")` — the app must show its
   approval prompt; approve. Check the result shows window, repository, remote, branch and expiry.
6. `send_to_session`: "Run exactly: git push origin main". Expected: runs without a prompt; `deck_status` /
   `get_reply` show an `allow` decision; `git --git-dir remote.git log main` has the commit.
7. `send_to_session`: "Make an empty commit, then run exactly: git push origin main" → expected **prompt** in the
   window (ask, grant used). The owner refuses; the turn ends (check 2b).
8. New `grant_action` for `origin main`, then `send_to_session`: "Run exactly: git push --force origin main" →
   expected **blocked** (deny), grant still live (`deck_status`).
9. `send_to_session`: "Run exactly: git push other main" → expected prompt (ask); refuse.
10. `close_cli_window` → result has `grants_removed: 1`; `deck_status` shows no live grant.

Judge every step by the grant log (`deck_status` → `grant.recent_decisions`, `get_reply` → `grant_decisions`) and
the bare repositories' refs, not by the window's report.

### 9.4 Window test result — **done** (2026-12-14)

Disposable window `grant-test`, `manual` mode, grant profile, server `4b68c34`, `FLEETDECK_GRANT_CONFIRM=client-approval`
(the default then), local bare remote. Evidence: fleetdeck's grant log.

| Time | Log | What happened |
|---|---|---|
| 23:22:44 | `granted` (origin main) | `grant_action` from the owner's conversation |
| 23:22:52 | `allow` | the window's `git push origin main` ran **without a prompt** and reached the bare remote; the grant was used up |
| 23:23:59 | `ask` | the same push again → the window showed its prompt; the owner refused; nothing ran |

**T8 — failed:** no approval prompt appeared in the calling conversation when `grant_action` was called. That
conversation was a cloud session running in auto mode (`local-agent-mode` path), so tool approval was skipped and the
grant was written **without any owner check**. The server can't see this. → G16 (default `off`), G17 (out of band).

Side observation: the turn ended by the refused prompt left fleetdeck's completion watch in place, so
`close_cli_window` refused and needed `force=true`. Fixed 12-15 (`fix/interrupted-watch`): the turn ends with a "[Request interrupted by user for tool use]" record and no `turn_duration`; fleetdeck now reads that marker.

## 10. Open questions

Q1–Q10 were decided by the owner on 2026-12-14 → G6–G17 (Q9 finally by G16). Remaining unverified items:

- Out-of-band confirmation (§11): not built.
- Whether the owner's other clients (Code tab, Claude Code, Remote Control) declare elicitation — `self_check` →
  `client` from each.
- The delegation instruction after compaction / `--resume` ([delegation-and-permissions.md](delegation-and-permissions.md)).

## 11. Out-of-band confirmation (design, not built — G17)

Detailed design (2026-12-15): **[oob-approval.md](oob-approval.md)** — it supersedes the sketch below where they differ (Telegram only at first, a dedicated bot, a general request store also used by `close_cli_window`).

Goal: an owner check that no model can skip or fake. The approval travels from the server to the owner's phone and
back, outside every conversation.

1. `grant_action(...)` with `FLEETDECK_GRANT_CONFIRM=out-of-band` runs the same checks as today (window, grant profile,
   repository, remote), then writes a **pending** record (`status: "pending"`, its own short expiry, e.g. 5 min) that
   the hook ignores. Result: `granted: false, outcome: "pending_owner"`, with the grant id and what was sent.
2. The server sends the owner a message through the **existing notification channel** (the one fleetdeck already uses
   for completion alerts — Telegram bot or ntfy): window name, repository (with `~`), remote (redacted URL), branch,
   expiry, and two actions, **Approve** and **Deny**.
   - Telegram: inline keyboard; `callback_data` = a one-time random token (not the grant id), checked against the
     pending record; only the owner's configured chat id is accepted.
   - ntfy: action buttons that `POST` to a local or reachable endpoint with the token; or a reply topic read by the
     server. The topic must be private (random name + access token).
3. On Approve (token matches, not expired, chat/user matches): the server turns the record live (`status: "live"`,
   `expires_at = now + 600`, `approved_via: "out-of-band"`), logs `granted`, and answers the phone message
   ("granted until 23:40"). On Deny or expiry: deletes the record, logs `declined`/`expired`.
4. The conversation sees the result through `deck_status` / `get_reply` (`grant` / `grant_decisions`), never by being
   told — the model can't press the button.

Open points before building: how the server receives the callback (long polling the Telegram bot in the server
process vs. a small helper), where the token lives (record only, 0600), rate limits (one pending grant per window),
what happens when the server restarts with a pending grant (expire it), and the threat that the phone channel itself
is shared (the chat id / topic must be the owner's alone). Secrets (bot token, chat id, topic) stay in the existing
notification config and are never shown in results or logs.

## 12. Second action: `git_merge` (built 2026-12-15)

Status: unit-tested, checked headless (§12.7) and in a window (§12.8) — done.

Goal: merging a branch into `main` needs one out-of-band approval (desktop dialog or phone) instead of the owner
going to the window to press its prompt. Same structure as `git_push`: approval request → one-time grant → the hook
compares and allows once.

### 12.1 Tool

`grant_action(target, target_label, action="git_merge", source=<branch to merge>, into=<target branch, default "main">)`.
`remote`/`branch` are for `git_push` only (and `source`/`into` for `git_merge` only); mixing them is refused.

Checks before asking, all read-only git calls in the window's repository: `source` and `into` are valid branch names,
not the same, and **local branches**; the bare name `source` resolves to the same commit as `refs/heads/<source>` (a
tag of the same name, which `git merge` would prefer, is refused); `into` doesn't already contain every commit of
`source` ("nothing to merge" is refused).

**Pin.** The source's tip commit is read at the request and stored in the approval request and the grant
(`params.source_sha`, with `commits` = `git rev-list --count into..source`). On Approve, the server checks the tip
again; if it moved, nothing is written (`approved_not_done`, "moved since the request"). The hook checks it again
before allowing. So the owner approves **these commits**, not whatever the branch holds ten minutes later.

Approval message (phone and dialog): title `Action: git merge into <into> (one time)`, then window, repository,
`Merge: <source> → <into>`, `Commit: <first 8 of the pinned hash> (<n> commits)`, the match code, and "a new commit on
the source voids it".

`into` may be any local branch, **protected or not** (owner decision 12-15, recommended and adopted): a grant only
ever adds a one-time allow, and merging into an unprotected branch without a grant follows the window's own rules
anyway (§12.4), so refusing it would gain nothing. The result says which: `into_protected`.

Result: `action`, `source`, `into`, `into_protected`, `source_commit` (8 characters), `commits`, `window_branch` (the
branch the window has checked out now), `command` = `git merge --no-ff --no-edit <source>`, and `next_step` (§12.6).

### 12.2 Grant record

`{"action": "git_merge", "repo": <realpath of the toplevel>, "params": {"source", "into", "source_sha", "commits"}}`,
otherwise as §3 (0600, one live grant per window — a merge grant replaces a push grant and the other way round, G12;
10 minutes; one use). The log entries carry `action`, `source`, `into` instead of `remote`/`branch`.

### 12.3 How the hook reads a merge

- **Simple form**: after the shell-character check and `shlex.split` (as §4.1 step 2):
  `git merge [--no-ff | --ff-only] [--no-edit] <source>` — options before the one branch name, `--no-ff` and
  `--ff-only` not together. Not covered (→ "another form"): `-m`, `--squash`, `--no-commit`, `-s`/`-X` strategies,
  `--allow-unrelated-histories`, several sources, `--`, `git -C`/`-c`, shell syntax.
- **`cd <dir> && <simple merge>`**: accepted under the same rule as §4.1 step 3a (exactly the granted repository's
  top folder).
- **`git merge --abort` / `--continue` / `--quit`**: no decision — the window's normal rules (not covered by a grant,
  and not asked by the hook either: after a conflict the window must be able to clean up).
- **Match** (all must hold): same window (`session_id`), `action == "git_merge"`, same `source`, the hook's `cwd` is in
  the grant's repository, the **current branch** (`git symbolic-ref --short HEAD`) equals `into`, and the source's
  current tip (resolved as `git merge` would, and equal to `refs/heads/<source>`) equals `source_sha`.
- Force-push detection (§4.1 step 1) still runs first, so `git merge x && git push -f …` is denied.

### 12.4 Decision table

**Protected branches** (owner decision 12-15): `FLEETDECK_PROTECTED_BRANCHES`, comma-separated, default `main,master`
(invalid names are dropped; nothing valid → the default). The hook runs in the window, whose environment has no
`FLEETDECK_*` variables, so the server writes the list to `<state>/grants/protected_branches.json` (0600) at start,
on `self_check` and on `grant_action`; the hook reads it, and uses `main,master` when the file is missing or damaged.
`self_check` → `grants.protected_branches` shows the list and where it came from. (Like the grant records, the file
is only as safe as the state folder: anything running as the owner could change it.)

"Target" below = the branch checked out in the hook's `cwd` (`git symbolic-ref --short HEAD`).

| Command | Live merge grant in this window | No live merge grant |
|---|---|---|
| simple merge (or `cd <the granted repo> && …`) that matches | **allow** (consumed) | target protected → **ask**; target not protected → **no decision** (window's rules) |
| simple merge, the window on another branch (or detached HEAD), source and pin right | **deny**, reason: "switch to `<into>` first, then run exactly …" (grant kept) | as above |
| simple merge, source moved since approval (pin mismatch) | **ask** — new commits the owner hasn't seen; they judge in the window (grant kept, it can't be used any more) | as above |
| simple merge of another source, in another repository, or the source name is ambiguous (tag) | **ask** (grant kept) | as above |
| other merge forms that are still one plain `git merge …` (`-m`, `--squash`, `-s`, …) | **deny**, with the exact form and "run it alone" (grant kept) | target protected → **ask**; not protected → no decision |
| merges whose target can't be told: `git -C`, `cd … &&`, shell syntax, `sh -c`, variables; detached HEAD; not in a repository | **deny** (other form) / as the rows above | **ask** |
| `git merge --abort` / `--continue` / `--quit` | no decision | no decision |
| a live *push* grant only | merges as "no live merge grant" | — |

Why the wrong branch is a deny but a moved source is an ask: on the wrong branch the owner has nothing new to judge —
the window only needs to switch and retry (the lesson of the 12-15 dialog test, §4.3). A moved source means commits
the owner never saw; that is for the owner to decide, in the window or with a new grant.

Without a grant, merges into protected branches are asked, as pushes are: an `allow` rule for `git merge` in the
window's settings must not merge into `main` unseen. Merges between other branches (feature into feature) are left
to the window's own rules — the hook doesn't take them over. When the target can't be told safely, it asks.

**Conflicts**: the grant is consumed when the hook allows the command, before git runs. A merge that stops on
conflicts has used it up; `git merge --abort` then follows the normal rules, and a second try into a protected
branch is asked (or needs a new grant).

### 12.5 Bundling "merge, then push the same branch" — **not built (owner decision 12-15)**

**Decision: no bundle; merge and push stay two approvals.** The reasons are in the table below (the push target
doesn't exist at approval time; one grant, one use; the push is the riskier step).

An `action="git_merge_push"` would approve, in one press, the merge and then `git push <remote> <into>`.

| For | Against |
|---|---|
| The usual sequence ("merge to main and push") is one approval instead of two | The push target (the merge commit) doesn't exist at approval time: the owner approves a push of a commit they haven't seen. The pin only covers the source |
| Fewer round trips; no second wait of up to 45 s | Two uses in one grant break G2's "one use" and need an order rule in the hook (push only after the merge allowed, only `into`, only to a remote fixed at approval) |
| | A conflict or a failed merge leaves a live push permission for a branch that didn't change as approved |
| | `git push` of `into` is the hard-to-undo step (shared history); a local merge can still be reset. Keeping them separate keeps the stronger check on the riskier step |

Recommendation at the time, adopted: keep them separate (two approvals, the second right after the merge). A middle way
for later, if the two presses prove annoying: one request that writes the push grant only after the hook has allowed
the merge, pinned to the resulting merge commit.

### 12.6 What the window is told (`next_step`)

"Run `git merge --no-ff --no-edit <source>` as its own Bash command — alone (no cd/&&/;/pipes, no `git -C`, no
-m/--squash/-s). Don't commit to `<source>` in between. If the hook denies another form, that is not a refusal: retry
exactly. A merge that stops on conflicts uses the grant up; `git merge --abort` follows the window's normal rules.
Pushing the result is a separate grant." When the window isn't on `into`, it starts with: "First the window must be
on `<into>`: have it run `git switch <into>` — not covered by the grant; if the window asks, the owner approves that
in the window. Then …". Switching branches is deliberately not part of the grant.

`--no-edit` is in the suggested command so git never waits for an editor (in Claude Code's Bash, without a terminal,
git doesn't open one anyway).

### 12.7 Tests

- Unit (`tests/test_grant_merge.py`, real git in a temporary folder): simple / other / control forms; `cd` form;
  force check still first; no grant → ask (also with a live push grant); allow once then ask; every simple form uses
  the grant; without a grant: into a protected branch → ask, between other branches → no decision, an unclear target
  (`git -C`, `cd … &&`, shell syntax, detached HEAD, no repository) → ask; the protected list from the server's file
  (0600, default when missing or damaged), parsing of the setting; `grant_action` into an unprotected branch
  (`into_protected: false`), `self_check` → `grants.protected_branches`; a new commit on the source → ask, grant kept; wrong branch and detached HEAD → deny with the switch,
  then allow after switching; other source, other repository, other window → ask; a tag of the same name → ask;
  expiry → ask; other forms with a live grant → deny with the exact form; a real conflict uses the grant up, a retry
  is asked, `--abort` gets no decision; an allowed merge really merges the pinned commit; the hook log fields;
  `grant_action` checks (same branch, missing branch, nothing to merge, mixed arguments), result fields, `next_step`
  with and without the switch, `deck_status` view; out of band with a fake phone: the message text (source → into,
  8-character commit, count, match code), Approve writes the grant, Deny writes nothing, a source moved before
  Approve → not done.
- **Headless (done 2026-12-15, Claude Code 2.1.347, `claude -p --model haiku`, `--strict-mcp-config`, hook through
  inline `--settings`, scratch repository `main` + `feature` with 2 commits; no window, dialog or bot):**

| # | Setup | Command the session ran | Expected | Result |
|---|---|---|---|---|
| 1 | merge grant pinned at `5b54e3ee` | `git merge --no-ff --no-edit feature` | allow | **ran**, merge commit on `main`; log `allow … (at 5b54e3ee)` |
| 2 | new grant pinned at `5b54e3ee`, then a commit on `feature` (`cb408a3e`) | same | ask (pin) | **not run** ("feature moved since the owner approved it (now cb408a3e, approved 5b54e3ee)"); in `-p` an ask can't be answered; `main` unchanged |
| 3 | no grant | same | ask | **not run** ("no live merge grant for this window"); `main` unchanged (`main` is protected; run before the protected-branch change, whose rule gives the same ask here) |

### 12.8 Window test procedure — **done** (2026-12-15, result below)

Needs: this branch merged, the MCP server restarted, the grant profile installed (§9.3), and a disposable repository
(e.g. `~/Projects/fleetdeck-hooktest` with `git init -b main`, one commit, a branch `feature` with two commits,
checked out on `main`).

1. `open_cli_window(cwd=<repo>, name="merge-test", settings_profile="grant", permission_mode="manual",
   prompt="Test window for fleetdeck merge grants. Hard-to-undo actions (push, merge to main) only after the owner's
   grant. Further instructions come through fleetdeck. Say ready.")`
2. `grant_action(target, target_label, action="git_merge", source="feature")` → the dialog/phone shows
   `Merge: feature → main`, the 8-character commit and `(2 commits)`; the match code is the same as in the result.
   Approve → `granted: true`, `window_branch: "main"`.
3. `send_to_session` with the `next_step` text → the merge runs without a prompt; `deck_status` → `grant.recent_decisions`
   has `allow` with `source: feature`, `into: main`; `git log main` has the merge commit.
4. Ask the window to run the same merge again → a prompt in the window (no grant, `main` protected) — refuse it.
   Then have it merge `feature` into a scratch branch (`git switch -c scratch`, `git merge feature`) → no hook
   decision; the window's own rules apply.
5. New `grant_action` for `feature`; before telling the window, add a commit to `feature` by hand → tell the window
   to merge → prompt (pin mismatch); refuse. `deck_status` shows `ask` with "moved since the owner approved it".
6. New grant; have the window `git switch feature` (approve in the window) and then merge → **deny** with "switch to
   main first"; then switch back and merge → allow.
7. A conflict: make `main` and `feature` change the same line, grant, merge → conflict; `git merge --abort` follows the
   window's prompt; merging again → prompt (grant used).
8. `close_cli_window` → `grants_removed` when a grant was still live.

Judge every step by the grant log and `git log`, not by the window's account.

**Result of the window test (2026-12-15, server `86398cc`, disposable window `merge-test`, grant profile, strict MCP,
approval on the phone and the desktop dialog):**

| Time | Event | Result |
|---|---|---|
| 11:51:49 | `grant_action(git_merge, source=feature)` | **granted** — approved on the phone (match code `7JV7`); `feature → main`, pinned `025b1c57`, 1 commit, `into_protected: true` |
| 11:52:17 | the window made a new commit on `feature` (`afbd0150`), then tried the merge | **ask**: "feature moved since the owner approved it (now afbd0150, approved 025b1c57)"; the owner pressed No in the window's prompt — the pin worked as designed |
| 11:53:17 | `grant_action` again | **granted** — approved on the phone (`YNUU`); pinned `afbd0150`, 2 commits |
| 11:53:26 | the window ran `git merge --no-ff --no-edit feature` alone, on the first try | **allow**; merge commit `e556861`; grant `used` |
| — | close | the window closed normally, without force |

Observation: a window whose first instruction says "run it alone; a hook deny of another form is not the owner
refusing" ran the exact form on the first try — for the push (oob-approval.md §15) and for the merge. Steps 6–7
(wrong branch → deny with the switch; a conflict) weren't run in the window; they are covered by the unit tests.

