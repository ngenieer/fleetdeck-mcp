# Out-of-band owner approval (phone and desktop)

Status: **first version built, not yet tried with a real bot or a real dialog** (2026-12-15; `fleetdeck/approvals.py`,
wired into `grant_action` and `close_cli_window(force=true)`; unit-tested with a fake Bot API and a fake dialog). The
owner decided the open questions on 2026-12-15 (D1–D9), then changed the channel rule the same day (D10, which
supersedes D1 and D4 where they differ). Follows from
[grant-action.md G16, G17, §9.4, §11](grant-action.md#11-out-of-band-confirmation-design-not-built--g17) and the
client-approval limit in [delegation-and-permissions.md](delegation-and-permissions.md#client-side-confirmation-can-be-skipped).
Tracked in [ROADMAP.md §5](../ROADMAP.md#5-hardening). **Setting up the bot: [§17](#17-setting-up-the-approval-bot).**

## Decisions (owner, 2026-12-15)

| # | Decision |
|---|---|
| D1 | `close_cli_window(force=true)`: the **middle option**. When the approval bot is configured, force needs the owner's Approve on the phone. Without it, the in-chat form or the desktop dialog still confirm force; when only client-approval is available, force is **refused**. |
| D2 (Q1) | First version: **Telegram only** (no ntfy). |
| D3 (Q2) | A **dedicated approval bot**, never the notification bot. Settings are separate from `FLEETDECK_TELEGRAM_*`: a 0600 file `~/.config/fleetdeck/approval-telegram.json`, or `FLEETDECK_APPROVAL_TELEGRAM_TOKEN` / `_CHAT_ID` (/ `_USER_ID`). |
| D4 (Q3) | `FLEETDECK_GRANT_CONFIRM` default: **out-of-band when the approval bot is configured, else off.** |
| D5 (Q4) | `close_cli_window`: **only `force=true`** goes to the phone. A normal close works as before. |
| D6 (Q5) | A pending request expires after **120 s**; the tool waits up to **45 s** for the answer. |
| D7 (Q6) | The outcome is seen in `deck_status` and `get_reply` (`approval`). **No separate status tool.** |
| D8 (Q7) | After a Deny, the window is **not** told anything. |
| D9 (Q8, Q9) | No Remote Control approval path (the server can't put a button there). Next action to add: **merge to `main`** (ROADMAP §5). |
| D10 (later on 2026-12-15) | **Two out-of-band channels, asked at once: the desktop dialog and the phone; the first answer counts.** The other channel is then tidied up (the phone message edited to "approved/denied on the desktop", the dialog closed). Both show the same match code and the same request. **A locked screen gets no dialog** (phone only); when the lock state can't be read, the dialog is shown (the phone goes along anyway). **Without the bot, the dialog alone approves.** If no channel can ask (screen locked without a bot, no dialog program or session, timeout), the failure rules apply: no grant, approve in the window's prompt; force refused. `FLEETDECK_GRANT_CONFIRM` default: out-of-band when **either** channel exists, else off. The in-chat form no longer confirms `force=true`. |

### Why D10: reachability, not security

The desktop dialog had been treated as a lesser check. It isn't: the server starts it, the model can't press it, and
its answer never passes through a conversation — it is out of band exactly like the phone button. It was set aside
only because of **reachability**: the server can't know whether the owner is in front of this screen. A request
arriving through the Desktop app doesn't mean the owner is at the desktop — on 2026-12-15 the owner was following a
cloud conversation on the phone while fleetdeck was connected through the Desktop app (`local-agent-mode`). Asking on
both channels at once removes the guess: whichever the owner can reach answers, and a locked screen (owner away) skips
the dialog. The remaining risk of an unattended unlocked screen is someone at the keyboard pressing Approve — the same
person could type into the window directly.

## 0. Why

Every owner check that runs *through the calling client* can be skipped without the server knowing:

- `grant_action` with `FLEETDECK_GRANT_CONFIRM=client-approval`: on 2026-12-14 a conversation in auto mode wrote a grant
  with no prompt (grant-action.md §9.4).
- `FLEETDECK_CONFIRM=client-approval` (window choice for `send_to_session`, the confirmation of `close_cli_window`): on
  2026-12-14 a conversation in auto mode called `close_cli_window` four times and no confirmation appeared on screen.
  The result's `confirmed: "the client reports the user picked it"` is the model's claim, not a check.

The checks that can't be skipped are the ones outside the conversation: the window's own permission prompt (enforced
by the grant hook's `ask`) and the desktop dialog (zenity, only on this computer's screen). Out-of-band approval adds
a third: an Approve/Deny button on the owner's phone, sent and read by the server itself. No model sits on that path,
so none can press the button or fake the answer.

**Enforcement stays where it is.** The grant hook in the window decides `allow`/`ask`/`deny`; out-of-band approval only
decides whether the server writes a live grant (or performs a forced close). It adds no new way to run anything.

## 1. Scope

| Action | Channels asked (D10) | No channel can ask |
|---|---|---|
| `grant_action` (`git_push`) | desktop dialog (unless the screen is locked) and phone (if the bot is configured), at once | no grant; approve in the window's own prompt |
| `close_cli_window(force=true)` | same | refused (`force_refused` / `approval_channel_error`) |
| `close_cli_window` (no force) | unchanged (D5): `FLEETDECK_CONFIRM` rules | unchanged |

Not in scope: window choice for `send_to_session` (frequent, reversible). Next candidate: merge to `main` (D9). Rule for
adding an action: hard to undo, rare, and fully described by fields the server can show (§4).

## 2. Flow

```
desktop conversation ── grant_action(W, origin, X)            (or close_cli_window(W, force=true))
  │
  ▼
server: same checks as before (window open, pid/start time, grant profile, repo, remote)
        → writes request  <state>/approvals/<request_id>.json   status=pending, nonce digest, expires_at (+120 s)
        → desktop: dialog available and screen not locked? → zenity question dialog [Approve] [Deny] (same text, match code)
        → phone (bot configured): first request of this process: getChat must say "private";
          sendMessage to the configured chat: what, where, expiry, match code, [Approve] [Deny]; start the poller
        → neither reached → expired (channel_error)
  │
  ├── the tool call waits up to 45 s (FLEETDECK_APPROVAL_WAIT); else returns outcome="pending_owner"
  │
  ▼
owner: presses Approve or Deny on the phone or in the dialog (or nothing)
  │
  ▼
server: phone → poller (getUpdates, long poll, outbound HTTPS only, no inbound port): chat id and user id match?
                nonce matches a pending request on that message?
        desktop → a watcher thread per dialog: exit 0 = Approve, 1 = Deny (also closing the dialog), 5 = timed out
        → one decision path for both (ApprovalService.decide): pending → approved/denied, one-way under the lock,
          so of two answers racing exactly one counts; the loser gets "already decided"
        → Approve: re-check the target (same pid/start time, same remote / still closable) → act (grant live / window closed)
          Deny / expiry: nothing done
        → tidy up: phone message edited (buttons removed, "approved on the desktop" etc.), dialog closed (terminated)
  │
  ▼
conversation sees the outcome: in the waiting tool call, or later through deck_status / get_reply ("approval")
```

The model never receives the nonce or anything it could replay.

## 3. Request record and state machine

### 3.1 Record

`<state>/approvals/` (0700), one file per request `<request_id>.json` (0600), written atomically (exclusive temp file,
fsync, rename) under a thread lock plus an `flock` on `approvals/.lock`, so several fleetdeck servers sharing the state
folder (Desktop and Claude Code each start one) don't race.

```jsonc
{
  "v": 1,
  "request_id": "b3c1…",                    // uuid4 hex; appears in results and logs
  "kind": "grant" | "close_window",
  "params": {"repo": "/home/u/Projects/app", "remote": "origin", "remote_url_sha256": "9f2c…",
             "branch": "X", "force": false},      // kind=grant; {"force": true} for close_window
  "window": {"session_id": "…", "pid": 12345, "proc_start": "987654321", "name": "grant-test"},
  "title": "Action: git push (one time, no force)", "lines": ["Window: …", "Repo: …", …],
  "match_code": "K7QD",                      // shown in the tool result AND on the phone
  "nonce_sha256": "…",                       // the nonce itself is only in the Telegram buttons
  "message_id": 812,                         // to check the callback and edit the message
  "channels": {"phone": "sent", "desktop": "shown"},  // or off / failed (…) / unavailable (…) / skipped (screen locked)
  "status": "pending",
  "created_at": 1765716000.0, "expires_at": 1765716120.0,
  "owner_pid": 4242, "owner_start": "…",     // the server process that created it (restart handling, §8)
  "decided_at": null, "decided_via": null,   // telegram | desktop | timeout | restart | channel_error | replaced | not_done | grant_unused
  "result": null                             // e.g. {"grant_id", "grant_expires_at", "note"} or {"close": {…}}
}
```

No token, no chat id, no full remote URL (only its digest) in the record.

### 3.2 States

```
            ┌────────── Deny ─────────► denied      (terminal)
            │
pending ────┼── no answer by expires_at / server restart / channel error / replaced ─► expired   (terminal)
            │
            └── Approve ─► approved ──► used        (terminal)
                    │          │
                    │          └── grant not used within 600 s ─► expired (grant_unused)
                    └── re-check failed (window changed, remote changed, now waiting on a prompt) ─► expired (not_done)
```

| State | Meaning |
|---|---|
| `pending` | sent, waiting for the owner; **no effect anywhere** (the hook never reads `approvals/`) |
| `approved` | owner pressed Approve; for `grant` the grant record is written (its 600 s start now) |
| `used` | `grant`: the hook consumed the grant (seen in the grant log); `close_window`: the server closed the window |
| `denied` | owner pressed Deny |
| `expired` | see `decided_via` |

Transitions are one-way under the lock. A second press (double tap, second device) finds the request no longer
pending: "already decided", no effect. `approved` → `used` / `expired` for grants is updated when `deck_status` or
`get_reply` looks at the window.

### 3.3 Limits

- At most **one pending request per window and kind**: a new one replaces it (old phone message edited to "replaced").
- At most **three pending** in total.
- After a **Deny**, the same window + kind can't be asked again for **2 minutes** (`outcome: "refused"`).
- Terminal records are deleted after 24 h.

## 4. The phone message

Plain text (no parse mode, so names can't add formatting or links), control characters removed, lines cut to 120
characters:

```
fleetdeck approval  K7QD
Action: git push (one time, no force)
Window: grant-test
Repo: ~/Projects/app
Remote: origin → https://github.com/owner/app.git
Branch: feature-x
After approval the window may push once within 10 minutes.
Approve by 23:32
[ Approve ]  [ Deny ]
```

```
fleetdeck approval  M2PA
Action: close window (force: interrupts work in progress; killed after 10 s)
Window: grant-test · working
Folder: ~/Projects/fleetdeck-hooktest/work
The conversation is saved; claude --resume continues it.
Approve by 23:32
[ Approve ]  [ Deny ]
```

The remote URL is shown without credentials (`grants.redact_url`). After the decision the server edits the message:
`✔ approved on the phone 23:30 — one push allowed until 23:40` / `✔ approved on the desktop 23:30 …` /
`✖ denied on the desktop 23:30` / `expired (no answer)` / `expired (server restarted)` / `expired (channel error)` /
`replaced by a newer request` / `not done: <reason>`.

The desktop dialog shows the same text (HTML-escaped, so names can't add markup) plus "The same request is on your
phone; the first answer counts." Its title carries the match code; **Deny is the default button** (`--default-cancel`),
so a stray Enter doesn't approve; its own timeout is the time left until the request expires.

## 5. Nonce and callback data

- Per request, a fresh nonce `secrets.token_urlsafe(16)` (128 bits). Buttons carry `fd1:a:<nonce>` / `fd1:d:<nonce>`
  (29 bytes; Telegram allows 64).
- The record keeps only `sha256(nonce)`; the poller hashes what it receives and compares (`compare_digest`) against
  **pending** records only, and also requires the callback's `message_id` to be that request's message. So one
  request's approval can't approve another, and a used, denied or expired nonce does nothing.
- Malformed data → "Unknown or expired request.", no effect.

## 6. Who may answer

- A callback counts only if `message.chat.id == chat_id` **and** `from.id == user_id` (`user_id` defaults to
  `chat_id`, the same number in a private chat). Anything else is ignored without an answer.
- `chat_id` must be positive (group and channel ids are negative) and `getChat` must report `private` before the first
  message is sent; otherwise the request expires with `channel_error`.
- `getUpdates` asks only for `callback_query` updates.

## 7. Secrets

- Sources (D3): the file `~/.config/fleetdeck/approval-telegram.json` (or the path in `FLEETDECK_APPROVAL_CONFIG`), if
  it exists — then the environment isn't used. The file must be a regular file owned by you, mode 0600 (nothing for
  group/others), in a folder not writable by group/others, at most 4 KiB; otherwise it is refused with the reason
  (`self_check.approval.problem`). Otherwise `FLEETDECK_APPROVAL_TELEGRAM_TOKEN`, `FLEETDECK_APPROVAL_TELEGRAM_CHAT_ID`,
  `FLEETDECK_APPROVAL_TELEGRAM_USER_ID` (optional). The file is preferred: environment variables end up in the MCP
  client's config file and in `/proc/<pid>/environ`.
- The configuration is read on every use, so a changed file takes effect without a restart.
- Windows that fleetdeck opens don't get `FLEETDECK_*` variables (`_terminal_env`).
- Never output: the token and chat id are not in results, `self_check`, the server log, records or exception texts.
  Every Bot API call goes through `TelegramAPI.call`, which reports failures only as `http <code>`, the exception class
  name, or `api error` (the token is part of every Bot API URL, and `urllib` errors carry the URL). `self_check` shows
  only whether the env variables are set.

## 7a. The desktop dialog channel

- Program: `zenity`, `kdialog` or `yad` (as for the window-choice dialog; `fleetdeck/dialogs.py`): the first installed in
  that order, or the one `FLEETDECK_DESKTOP_DIALOG` names (then only that one). None installed → the channel is
  unavailable. `self_check` → `approval.desktop.program` / `program_setting`. Exit codes are evened out: Approve = 0
  for all; Deny or closed = zenity 1, kdialog 1/2, yad 1/252; timed out = zenity 5, yad 70 (→ the request expires on
  its own time). kdialog has no timeout option, so the dialog stays until the watcher closes it at expiry or when
  another channel answers. Added 12-21 (ROADMAP §5); kdialog and yad are checked with fakes only, not on a real
  desktop.
- Environment: the MCP client may start the server without `WAYLAND_DISPLAY` / `DISPLAY` / `DBUS_SESSION_BUS_ADDRESS`
  (observed 2026-12-15: the server started by the Desktop app has none of them). As for the window-choice dialog, the
  server fills them in from the user session (`$XDG_RUNTIME_DIR/wayland-*`, `/tmp/.X11-unix/X0`, `$XDG_RUNTIME_DIR/bus`;
  `policy._native_env`). If there is still no display or no session bus, the channel is unavailable. `self_check`
  says for each variable whether it came from the server's environment or was filled in.
- Lock state: `gdbus call --session` to `org.gnome.ScreenSaver.GetActive`, then `org.freedesktop.ScreenSaver.GetActive`
  (3 s timeout each). `true` → no dialog; `false` → dialog; no answer → dialog.
- `FLEETDECK_APPROVAL_DESKTOP=off` turns the channel off (headless machines, tests).
- A dialog left behind by a server that exited does nothing when pressed (its watcher is gone); it closes at its own
  timeout.

## 7b. Channel interface and adding a channel

Since 2026-12-15 (`refactor/approval-channels`) every channel is an object meeting
`fleetdeck.approval_channels.base.ApprovalChannel`, and `ApprovalService` knows only the list of channels — no Bot
API, no zenity. Behavior didn't change (all earlier tests pass unchanged).

| Member | What it does |
|---|---|
| `name`, `via`, `where`, `label`, `title`, `asked_where`, `ask_priority` | names and texts: key in the record's `channels`/`reached` and self_check (`"phone"`), `decided_via` (`"telegram"`), "approved **on the phone**", summaries, "neither **the approval bot** nor …", "asked **on their phone**", order of asking (lower first: the dialog before the network message) |
| `from_settings(env, given, tuning)` (classmethod) | build from its own settings (file, environment) or from `given[name]` (tests, explicit callers) → (channel or None, report without secrets) |
| `describe(env, channel, report)` (classmethod) | its self_check section, also when not set up |
| `status()` | `{"available", "reason", …runtime}`; no network call |
| `attach(hub)` | receives the service (`decide`, `expire_due`, `channel_lost`, `pending`, `stopped`, `clock`, `root`) |
| `ask(rec, nonce)` | show the request — same match code and text everywhere (`approvals.render`) — and start receiving the answer → `(reached, "sent"/"shown"/"failed (…)"/…)` |
| answers | the channel's own poller or watcher calls **only** `hub.decide(request_id, "approve"/"deny", via)`; it never changes a request itself |
| `withdraw(rid)` | take the question away before the approved action runs (the dialog closes) |
| `finish(rec)` | after any decision or expiry, on every channel: show the outcome (phone message edited) or close what is open; idempotent |
| `failing_since(t)` | answers can't arrive since t → an expiry counts as `channel_error` |
| `stop()` | end threads, close what is open |

The service: `create` asks every channel by `ask_priority` and records `channels` (what each did, `off` for
registered channels not set up) and `reached`; no channel reached → expired `channel_error` naming each channel.
`decide` is the only state change (one-way under the lock, so of racing answers exactly one counts), then `finish`
on every channel. A channel that can no longer answer calls `hub.channel_lost`: the request expires only if no other
channel reached it.

**Adding a channel** (e.g. Slack):

1. Write `fleetdeck/approval_channels/slack.py` with a class meeting the contract (settings in its own file or
   environment variables; secrets never in reports, logs or errors — raise `ChannelError("http 401")`-style kinds).
2. Add the class to `REGISTRY` in `fleetdeck/approval_channels/__init__.py`.
3. Add a driver for it to `DRIVERS` in `tests/test_approval_channels.py` (build it with a fake API, answer as the
   owner, check it was tidied up); the shared contract tests then run over it. The test file refuses a registered
   channel without a driver.

Nothing else changes: `ApprovalService`, the tools (`grant_action`, `close_cli_window(force)`, `deck_status`,
`get_reply`) and `self_check.approval` read the channels from the registry. `tests/test_approval_channels.py` also
registers a third, test-only channel (`tests/fakes/fake_channel.py`, "pager") and checks that it is asked, decides,
is reported and races correctly with the other two — without any change to the service.

## 8. Fallback when there is no answer or no channel

Out-of-band failing **never falls back to a client-side check**:

| Case | `grant_action` | `close_cli_window(force=true)` |
|---|---|---|
| neither channel exists (no bot, no dialog program or session) | `grants_off` — or `approval_unavailable` with `FLEETDECK_GRANT_CONFIRM=out-of-band` — "approve the push in the window's own prompt" | `force_refused` |
| no bot and the screen is locked | `approval_channel_error` ("no approval channel reached"); nothing written; same next step | `approval_channel_error`; not closed |
| `sendMessage` / `getChat` fails | the dialog alone, if it was shown; else `approval_channel_error` | same |
| the dialog fails to start or is killed | the phone alone, if it was sent; else `approval_channel_error` | same |
| no answer within 45 s | `pending_owner` (the request stays open until 120 s) | `pending_owner` |
| no answer within 120 s | `expired`; nothing written; the window will prompt when it pushes | `expired`; not closed |
| poller errors (network, 409 another `getUpdates` consumer, 401 revoked token) | retried with backoff 2 → 30 s; a request that expires meanwhile gets `channel_error` | same |
| server restarts while a request is pending | at start, pending requests whose server process is gone become `expired` (`restart`); the phone message is edited when the bot is configured | same |
| owner denies | `denied_by_owner`; 2-minute cool-down | `denied_by_owner` |

A grant is never written without a button press; the window's own prompt (hook `ask`) remains the way to do the
action when phone approval isn't available.

## 9. Approval fatigue

Only hard-to-undo actions (§1); one grant covers one action once; the limits of §3.3; the message says what is
irreversible ("interrupts work in progress", "no force").

## 10. Polling

Option B (built): the poller thread starts with the first request and stops when no request of the state folder is
pending (after one final `getUpdates` that acknowledges the last update). Long poll up to 25 s, never past the next
request's expiry; an empty answer that comes back at once is followed by a 0.5 s pause. The `offset` is kept in
`<state>/approvals/offset` (0600). Any fleetdeck process sharing the state folder can act on any pending request
(the action is built from the record alone). The server never calls `deleteWebhook`.

**Webhook check.** getUpdates doesn't work on a bot that has a webhook (Telegram answers 409 Conflict). The phone
channel calls `getWebhookInfo` when it is built at server start and again at most every 5 minutes after (on the next
`self_check` or approval request), and a 409 from getUpdates counts the same. While a webhook is set the channel is
**not used**: `self_check` shows `approval.phone.available: false`, `reason: "webhook active, unusable"` and
`webhook: "active"` (or `"active (getUpdates 409 Conflict)"`) — never the webhook URL. fleetdeck doesn't remove the
webhook: it may belong to another service of the owner (it did on this machine: a Healthchecks integration on another
bot of the same account). Once the webhook is gone, the next check makes the channel usable again, without a restart.

## 11. Returning the outcome to the conversation

The tool waits up to `FLEETDECK_APPROVAL_WAIT` seconds (default 45, max 55) and returns:

| Outcome | `grant_action` | `close_cli_window(force=true)` |
|---|---|---|
| approved | `granted: true`, `approved_via: "out-of-band"`, grant id, expiry, the exact command | the close result, `confirmed: "owner approved on their phone (out of band)"` |
| still pending | `granted: false`, `outcome: "pending_owner"`, `approval: {request_id, match_code, expires_at, …}`, "don't call again" | `closed: false`, same |
| denied / expired / channel error / not done | `outcome: denied_by_owner / approval_expired / approval_channel_error / approved_not_done` | same |

Later: `deck_status` rows and `get_reply` carry `approval: {request_id, kind, status, match_code, expires_in_s |
decided_via, detail}` while a request for that window is pending or was decided in the last 10 minutes (D7). The
window is not told about a Deny (D8).

### 11a. Audit record (built 12-21)

Every request and its outcome is also appended to `<state>/audit/approvals.jsonl` (folder 0700, file 0600;
`fleetdeck/audit.py`), kept across restarts and the one-day sweep of request records:

| `event` | Written by | Fields besides `at`/`ts` |
|---|---|---|
| `requested` | `ApprovalService.create`; `grant_action` in client-approval / elicitation mode | `request_id`, `kind`, `action` (`git_push` / `git_merge` / `close_window_force`), `window` {session_id, window_name, cwd}, `sender` {sender, client}, `target` {remote, branch \| source, into}, `channels` reached |
| `decided` | every path out of pending (`ApprovalService._finish`, no channel reached, startup orphans) | the same, plus `outcome` (`approved` / `denied` / `timeout` / `approved_not_done` / `expired`), `channel` (`phone` / `desktop` / `client-approval` / `elicitation`, when one decided), `reason` (`restart`, `replaced`, `channel_error`, … or why an approved action wasn't done), `grant_id` |
| `grant_used` / `grant_denied` | the grant hook (allow with a grant / deny) | `window` {session_id, cwd}, `action`, `target`, `grant_id` |
| `grant_unused` | the server, when an approved grant ran out unused | as `decided`, without `outcome` |

`sender` is the label the requesting conversation passes as `grant_action(sender=…)` / `close_cli_window(sender=…)`
plus the MCP client name — not verified. Every entry passes a field whitelist: no token, chat id, remote URL, match
code, nonce, message text or command text. Past 256 KB the file is renamed to `approvals.jsonl.1` (replacing the older
one). A failed write is logged and never changes an outcome. `self_check → approval.audit` shows the file and a
summary of the last 5 entries (there is no separate tool).

## 12. Threat model

| Threat | Effect | Covered by | Limit |
|---|---|---|---|
| Prompt-injected **conversation** asks for a grant or a forced close | a phone message the owner didn't expect | the owner denies; cool-down; match code ties it to a conversation | a careless approval → one push of one branch (no force), or one forced close (conversation saved) |
| Model in a conversation in auto mode | can call the tool, can't press the button | the button is outside the conversation | — |
| **Telegram account takeover** | attacker can press Approve on requests that a model created | needs a pending request; bounded effect; GitHub branch protection | recommend Telegram 2FA and a passcode lock |
| **Bot token leaked** | attacker can call `getUpdates` (steal callbacks: denial of service, not approval), send fake messages (pressing them does nothing), and **edit the bot's messages** (show other text above a real request's buttons) | callbacks must come from the owner in the owner's chat; Approve approves the record's params, not the displayed text | a rewritten message could mislead — compare the match code with the tool result; revoke the token in BotFather on suspicion |
| **Same-account process** | can read the config file, write grant files directly, or run `git push` itself | not covered (as for grants, grant-action.md §5) | out-of-band guards against models, not local malware |
| Replay of an old approval | — | per-request nonce, one-way states, `message_id` check | — |
| Another chat or a group member presses the button | — | chat id + user id check; private chat required | — |
| Phone message content leaves the machine | window name, repo path, remote, branch | minimal fields; no message bodies | hide notification previews on the lock screen |

## 13. Relation to existing settings

- `FLEETDECK_GRANT_CONFIRM`: unset = `default` = out-of-band when the bot **or** the desktop dialog exists, else off
  (D10). Values: `off`, `out-of-band`, `client-approval`, `auto`, `elicitation` (the last three unchanged, with their
  warnings).
- `FLEETDECK_CONFIRM` governs only the window choice and the normal close. `force=true` always needs an out-of-band
  answer (D10).
- `FLEETDECK_APPROVAL_DESKTOP=off`: never use the desktop dialog for approvals.
- The notification bot (`FLEETDECK_TELEGRAM_*`) is not used (D3): it may be read by another program (e.g. a Claude Code
  Telegram channel plugin polling the same bot → `getUpdates` conflicts), it may be a group chat, and it is send-only.
- `FLEETDECK_APPROVAL_WAIT` (default 45, max 55): how long a tool call waits for the answer.

## 14. Implementation (first version)

- `fleetdeck/approvals.py` (standard library only): the channel-independent core — the request store, limits,
  message text (`render`, `final_text`), `ApprovalService` (create on every channel, `decide` — the one decision
  path —, wait, expiry, orphan expiry) and the process-wide `service()`.
- `fleetdeck/approval_channels/` (§7b): `base.py` (the `ApprovalChannel` contract, `ChannelError`), `telegram.py`
  (configuration loading and file checks, `TelegramAPI`, `TelegramChannel` with the poller), `desktop.py`
  (`ZenityDialog`: availability, lock state, dialog; `DesktopChannel` with the dialog watcher), and `__init__.py`
  with `REGISTRY` — the one place channels are registered.
- `fleetdeck/tools.py`: `_grant_mode` (D4), `_grant_out_of_band`, `_close_force_out_of_band`, the approve handlers
  `_approve_grant` / `_approve_close` (re-check, then act), `_approval_view` for `deck_status` / `get_reply`,
  `self_check.approval`; startup expires orphaned pending requests.

## 15. Tests

Unit tests (no network; fake Bot API in `tests/fakes/fake_telegram.py`):

- `tests/test_approvals.py`: request file 0600 / folder 0700, only the nonce digest stored; approve runs the action
  once and a double tap does nothing; deny + cool-down; a nonce only approves its own request (other message, used,
  unknown nonce); other chat / other user / group ignored; malformed callback data; non-callback updates; failing
  action → `not_done`; expiry; restart expires only requests of dead servers; send failure and non-private chat →
  `channel_error`; poll failure until expiry → `channel_error`; one pending per window, three in total; the poller
  delivers an answer to a waiting call and stops; offset file 0600; API errors carry no URL or token; request shape
  (no parse mode, `allowed_updates`); config file permission checks, bad values, environment and file precedence;
  control characters removed; webhook: `getWebhookInfo` keeps no URL, a webhook makes the phone unusable (request →
  `channel_error`, nothing sent), the check is cached and repeated (a webhook set or removed later is noticed), a
  failed check keeps the last answer, getUpdates 409 reports the same state, the `self_check` section shows it
  without URL or token.
- `tests/test_grants.py`: `grant_action` approve → live grant (`approved_via: out-of-band`) that the hook accepts, then
  `used`; deny → nothing, then cool-down; pending → `deck_status`/`get_reply` show it, a later Approve writes the grant;
  channel failure and expiry → nothing; a remote changed before Approve → not done; `self_check` without secrets;
  default is off without the bot.
- `tests/test_close_window.py`: force with phone approval closes; the phone decides even when the desktop dialog
  exists; pending then approved later; a window that started waiting on a permission prompt meanwhile is not closed;
  channel failure → refused; a normal close doesn't ask the phone; force with client-approval only → refused.

- Both channels (`tests/test_approvals.py`, fake dialog in `tests/fakes/fake_desktop.py`): the same text and match code
  on both; desktop answers first (phone message edited "on the desktop"); desktop deny; phone answers first (dialog
  terminated); simultaneous answers from both, 15 rounds → exactly one counts; locked screen → phone only, no dialog;
  unknown lock state → dialog shown; no bot → dialog alone (approve, timeout); no bot and locked / dialog fails /
  unavailable → `channel_error`; a killed dialog without a phone → `channel_error`; expiry closes the dialog; neither
  channel → no service; `DesktopChannel` status reasons, lock detection (GNOME, freedesktop, none), the dialog command
  (escaped text, Deny as default, timeout).
- `tests/test_close_window.py`: force through the (fake) dialog; phone and dialog asked together, the phone's Deny
  closes the dialog.

Manual dialog test (shows real dialogs on the screen — the owner runs it, at the computer; no bot needed;
`~/Projects/fleetdeck-hooktest` set up as in grant-action.md §9.3):

1. Restart the MCP client; `self_check` → `approval.desktop.available: true`, `lock_detection: "gdbus"`,
   `screen_locked_now: false`; `grants.effective_for_this_client` contains `desktop dialog`.
2. Open the disposable `grant-test` window (grant profile, `manual` mode). `grant_action(origin, main)` → a dialog
   titled "fleetdeck approval <code>" appears; the code matches the tool result. Check that **Deny** is highlighted.
   Press **Approve** → `granted: true`; the window's `git push origin main` runs without a prompt.
3. `grant_action` again → press **Deny** → `denied_by_owner`; asking again within 2 minutes → `refused`.
4. `grant_action` again and leave the dialog: after 45 s → `pending_owner`; press Approve → `deck_status` shows
   `approval.status: approved`.
5. Lock the screen (Super+L), then call `grant_action` from a conversation on the phone → no dialog appears; without
   the bot → `approval_channel_error` ("skipped (screen locked)"). Unlock and check nothing was left on the screen.
6. `close_cli_window(force=true)` on the busy disposable window → dialog → Approve closes it.
7. With the bot set up (§17): `grant_action` → dialog and phone message together; press on the phone → the dialog
   disappears; next time press in the dialog → the phone message changes to "approved on the desktop".

**Result of the manual dialog test (2026-12-15, server `f348d86`, disposable window `dialog-test`, grant profile, no
phone channel):**

| Step | Result |
|---|---|
| 1st `grant_action` | dialog shown; the owner pressed Deny → `denied_by_owner` (`decided_via: desktop`); match code `VD7H` matched the dialog |
| asked again at once | no dialog, `refused` (2-minute deny cool-down, "114 s left") — as designed |
| 2nd, after 2 minutes | Approve in the dialog → `granted` (code `4V3U`, live until 09:09) |
| the window's push | it ran `cd ~/Projects/fleetdeck-hooktest && git push origin main`: not the simple form → the hook **asked** in the window; the owner pressed No; the window took that as the owner refusing the push and refused to retry when told through fleetdeck to use the exact form ("bypassing a refusal"). Only after the owner told it directly in the window did it run plain `git push origin main` (09:01:42 allow, grant `used`). |
| close | the test window was closed normally, without force |

Dialog, lock-free path, deny, cool-down and approve worked. The push step showed a hook problem, fixed afterwards
(grant-action.md §4.1 step 3a, §4.3): while a grant is live, other push forms are **denied** with the exact form to
use instead of asked, and `cd <the granted repo> && git push <remote> <branch>` is accepted. Steps 5–7 were tested
with the phone below.

**Result of the phone and desktop test (2026-12-15, server `18ad312`, dedicated approval bot from the config file,
disposable window `phone-test`, grant profile):**

| Test | Result |
|---|---|
| 1. phone approve | match code `7UHN` the same in both places; 10:39:29 Approve on the phone → `approved` (`decided_via: telegram`); the owner saw the desktop dialog close by itself. 10:39:57 hook `allow`, grant `used`. The window ran the plain push on the first try (the first instruction told it to run the push on its own) |
| 2. desktop deny | match code `FVD4`; Deny in the dialog → `denied_by_owner` (`decided_via: desktop`); the owner saw the phone message updated |
| 3. locked screen | desktop `skipped (screen locked)`, only the phone asked; match code `JH3X`; Approve on the phone → `approved` (`telegram`) |
| 4. force close | screen locked → only the phone asked; match code `U6EE`; Approve → the window closed, `grants_removed: 1`, `confirmed: "owner approved on the phone (out of band)"` |

Seen during the setup (§17): the config folder `~/.config/fleetdeck` was writable by group/others, so the file was
refused (`problem: folder writable by group or others`); the owner fixed it with `chmod 700`. A malformed token was
refused too. Both fixes took effect without a restart (the file is read on every check).

With the real bot (after §17; disposable window, local bare remote as in grant-action.md §9.3):

1. `self_check` → `approval.phone.configured: true`, `grants.effective_for_this_client` mentions `phone`, no
   secret in the output.
2. `grant_action` → phone message; Approve → `granted`; the push runs without a prompt; grant log `allow`; `deck_status`
   → `approval.status: used`.
3. Deny → nothing written; the push prompts in the window; asking again within 2 minutes → `refused`.
4. No answer within 45 s → `pending_owner`; Approve later → `deck_status` shows `approved`.
5. No answer at all → `expired` after 120 s; message edited.
6. Press Approve twice / on an old message → "already decided".
7. Restart the MCP server while a request is pending → `expired (server restarted)`.
8. `close_cli_window(force=true)` on a disposable busy window → phone → Approve closes it; Deny leaves it open.

## 16. Open questions

None from the first round (decided as D1–D10). Unverified until the manual tests: the real dialog (look, default
button, timeout, closing when the phone answers), lock detection on other desktops than GNOME, whether a Telegram
client can send callback data that doesn't match the message's buttons (the nonce and `message_id` checks cover it
either way), and two fleetdeck servers polling the same bot (expected: 409 for one of them, retried).

## 16a. Channel roadmap (owner, 2026-12-15)

| Channel | Status | Why |
|---|---|---|
| Telegram bot | **first version** (built) | inline buttons, outbound long polling, no inbound port |
| Desktop dialog (zenity) | **first version** (built) | shown by the server itself; reachability only (D10) |
| Slack (Socket Mode) | next candidate | buttons; events over an outbound WebSocket, no inbound port |
| Discord (gateway) | next candidate | buttons; events over an outbound gateway connection, no inbound port |
| Passkey (WebAuthn) approval page | for higher assurance later | a signature from the owner's device instead of a chat account; needs the page reachable only on a private network (e.g. Tailscale) |
| Matrix | considered, on hold | approval by reaction instead of a button |
| ntfy | on hold | the reply topic must be kept secret |
| Pushover | on hold | no Deny button |
| One-time code typed back | on hold | the code passes through the conversation: room for social engineering |
| KakaoTalk | on hold | needs a business channel and an inbound server |
| Email, Signal | on hold | no buttons |

Adding a channel: **ready** (2026-12-15). Telegram and the desktop dialog are channel objects behind one contract;
a new channel is a new file in `fleetdeck/approval_channels/` plus one line in its `REGISTRY` — see §7b.

## 17. Setting up the approval bot

Do these steps yourself; fleetdeck never creates the file.

1. **Create a new bot** (not the notification bot): in Telegram, open **@BotFather**, send `/newbot`, choose a name and
   a username ending in `bot`. BotFather replies with the bot's **token** — keep it secret. Use this bot for approvals
   only. **A bot that has a webhook is not a dedicated approval bot**: another service receives its updates, and
   fleetdeck refuses it (`reason: "webhook active, unusable"`, §10) rather than remove the webhook.
2. **Keep the bot out of groups**: in BotFather, `/mybots` → your bot → *Bot Settings* → *Allow Groups?* → **Turn
   groups off**.
3. **Start a chat with it**: open your new bot in Telegram and press **Start** (or send any message). A bot can only
   message you after this.
4. **Find your chat id** (before fleetdeck uses the bot, so nothing else reads its updates): on this computer, open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser (replace `<TOKEN>`; don't paste it anywhere else).
   In the answer, `"chat":{"id": 123456789, … "type":"private"}` — that number is your chat id (in a private chat it is
   also your user id). If the list is empty, send the bot another message and reload.
5. **Write the config file** with your editor, not on the command line (so the token stays out of shell history).
   The folder must be **700** and the file **600**: a folder writable by group or others is refused, even if the file
   itself is 0600 (check with `ls -ld ~/.config/fleetdeck`; fix with `chmod 700 ~/.config/fleetdeck`):

   ```sh
   mkdir -p ~/.config/fleetdeck && chmod 700 ~/.config/fleetdeck
   (umask 077 && touch ~/.config/fleetdeck/approval-telegram.json)
   chmod 600 ~/.config/fleetdeck/approval-telegram.json
   ```

   Contents:

   ```json
   {"token": "<the token from BotFather>", "chat_id": 123456789}
   ```

   (`"user_id"` is optional; it defaults to `chat_id`.)
6. **Restart the MCP client** (e.g. quit and reopen Claude Desktop) so the new server code runs, then call `self_check`:
   `approval.phone.configured` must be `true` and `approval.phone.problem` absent; `grants.effective_for_this_client`
   must mention `phone`, and `approval.phone.webhook` must be `"none"`. A fix to the file (permissions, token) is
   picked up on the next `self_check` without another restart. Grants are on whenever a channel exists (D10) — already with the desktop dialog alone; to keep
   them off, set `FLEETDECK_GRANT_CONFIRM=off`.
7. **Protect the account**: turn on Telegram's two-step verification (cloud password) and a passcode lock, and hide
   message previews on the lock screen.
8. If the token may have leaked: BotFather → `/revoke`, then update the file.
