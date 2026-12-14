# Out-of-band owner approval (Telegram)

Status: **first version built, not yet tried with a real bot** (2026-12-15; `fleetdeck/approvals.py`, wired into
`grant_action` and `close_cli_window(force=true)`; unit-tested with a fake Bot API). The owner decided the open
questions on 2026-12-15 (D1–D9 below). Follows from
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

| Action | Without the approval bot | With the approval bot |
|---|---|---|
| `grant_action` (`git_push`) | off (default): nothing written, approve in the window's own prompt | the grant goes live only after Approve (D4) |
| `close_cli_window(force=true)` | in-chat form or desktop dialog; **refused** with client-approval only (D1) | phone Approve required, also when the desktop dialog exists |
| `close_cli_window` (no force) | unchanged | unchanged (D5) |

Not in scope: window choice for `send_to_session` (frequent, reversible). Next candidate: merge to `main` (D9). Rule for
adding an action: hard to undo, rare, and fully described by fields the server can show (§4).

## 2. Flow

```
desktop conversation ── grant_action(W, origin, X)            (or close_cli_window(W, force=true))
  │
  ▼
server: same checks as before (window open, pid/start time, grant profile, repo, remote)
        → writes request  <state>/approvals/<request_id>.json   status=pending, nonce digest, expires_at (+120 s)
        → first request of this process: getChat must say "private"
        → sendMessage to the configured chat: what, where, expiry, match code, [Approve] [Deny]
        → starts the poller if it isn't running
  │
  ├── the tool call waits up to 45 s (FLEETDECK_APPROVAL_WAIT); else returns outcome="pending_owner"
  │
  ▼
owner's phone: presses Approve (or Deny, or nothing)
  │
  ▼
server poller: getUpdates (long poll, outbound HTTPS only, no inbound port)
        → callback_query: chat id and user id match? nonce matches a pending request on that message? not expired?
        → Approve: re-check the target (same pid/start time, same remote / still closable) → act (grant live / window closed)
          Deny / expiry: nothing done
        → answerCallbackQuery + editMessageText (buttons removed, final state shown)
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
  "status": "pending",
  "created_at": 1765716000.0, "expires_at": 1765716120.0,
  "owner_pid": 4242, "owner_start": "…",     // the server process that created it (restart handling, §8)
  "decided_at": null, "decided_via": null,   // telegram | timeout | restart | channel_error | replaced | not_done | grant_unused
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
`✔ approved 23:30 — one push allowed until 23:40` / `✖ denied 23:30` / `expired (no answer)` /
`expired (server restarted)` / `expired (channel error)` / `replaced by a newer request` / `not done: <reason>`.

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

## 8. Fallback when there is no answer or no channel

Out-of-band failing **never falls back to a client-side check**:

| Case | `grant_action` | `close_cli_window(force=true)` |
|---|---|---|
| bot not configured | `grants_off` (D4) — or `approval_unavailable` with `FLEETDECK_GRANT_CONFIRM=out-of-band` — "approve the push in the window's own prompt" | in-chat form or desktop dialog; **refused** (`force_refused`) with client-approval only |
| `sendMessage` / `getChat` fails | `approval_channel_error`; nothing written; same next step | `approval_channel_error`; not closed |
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

- `FLEETDECK_GRANT_CONFIRM`: unset = `default` (D4). Values: `off`, `out-of-band`, `client-approval`, `auto`,
  `elicitation` (the last three unchanged, with their warnings).
- `FLEETDECK_CONFIRM` still governs the window choice and the normal close. For `force=true` it matters only when no
  approval bot is configured: then the form/dialog it allows confirm force, and `client-approval` alone is refused.
- The notification bot (`FLEETDECK_TELEGRAM_*`) is not used (D3): it may be read by another program (e.g. a Claude Code
  Telegram channel plugin polling the same bot → `getUpdates` conflicts), it may be a group chat, and it is send-only.
- `FLEETDECK_APPROVAL_WAIT` (default 45, max 55): how long a tool call waits for the answer.

## 14. Implementation (first version)

- `fleetdeck/approvals.py` (standard library only): configuration loading and file checks, `TelegramAPI`, the request
  store, limits, message rendering, `ApprovalService` (create, wait, poller, callback handling, orphan expiry).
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
  control characters removed.
- `tests/test_grants.py`: `grant_action` approve → live grant (`approved_via: out-of-band`) that the hook accepts, then
  `used`; deny → nothing, then cool-down; pending → `deck_status`/`get_reply` show it, a later Approve writes the grant;
  channel failure and expiry → nothing; a remote changed before Approve → not done; `self_check` without secrets;
  default is off without the bot.
- `tests/test_close_window.py`: force with phone approval closes; the phone decides even when the desktop dialog
  exists; pending then approved later; a window that started waiting on a permission prompt meanwhile is not closed;
  channel failure → refused; a normal close doesn't ask the phone; force with client-approval only → refused.

With the real bot (after §17; disposable window, local bare remote as in grant-action.md §9.3):

1. `self_check` → `approval.configured: true`, `grants.effective_for_this_client: "out-of-band (owner's phone)"`, no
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

None from the first round (decided as D1–D9). Remaining unverified until the real-bot test: whether a Telegram client
can send callback data that doesn't match the message's buttons (the nonce and `message_id` checks cover it either
way), and Telegram's behavior when the same bot is polled by two fleetdeck servers at once (expected: 409 for one of
them, retried).

## 17. Setting up the approval bot

Do these steps yourself; fleetdeck never creates the file.

1. **Create a new bot** (not the notification bot): in Telegram, open **@BotFather**, send `/newbot`, choose a name and
   a username ending in `bot`. BotFather replies with the bot's **token** — keep it secret.
2. **Keep the bot out of groups**: in BotFather, `/mybots` → your bot → *Bot Settings* → *Allow Groups?* → **Turn
   groups off**.
3. **Start a chat with it**: open your new bot in Telegram and press **Start** (or send any message). A bot can only
   message you after this.
4. **Find your chat id** (before fleetdeck uses the bot, so nothing else reads its updates): on this computer, open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser (replace `<TOKEN>`; don't paste it anywhere else).
   In the answer, `"chat":{"id": 123456789, … "type":"private"}` — that number is your chat id (in a private chat it is
   also your user id). If the list is empty, send the bot another message and reload.
5. **Write the config file** with your editor, not on the command line (so the token stays out of shell history):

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
   `approval.configured` must be `true` and `approval.problem` absent; `grants.effective_for_this_client` must say
   `out-of-band (owner's phone)`. With the file in place, grants are on (D4); to keep them off, set
   `FLEETDECK_GRANT_CONFIRM=off`.
7. **Protect the account**: turn on Telegram's two-step verification (cloud password) and a passcode lock, and hide
   message previews on the lock screen.
8. If the token may have leaked: BotFather → `/revoke`, then update the file.
