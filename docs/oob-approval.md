# Out-of-band owner approval (Telegram) — design

Status: **design only, nothing built** (2026-12-15, against `352f7dd`). Follows from
[grant-action.md G16, G17, §9.4, §11](grant-action.md#11-out-of-band-confirmation-design-not-built--g17) and the
client-approval limit in [delegation-and-permissions.md](delegation-and-permissions.md#client-side-confirmation-can-be-skipped).
Tracked in [ROADMAP.md §5](../ROADMAP.md#5-hardening).

## 0. Why

Every owner check fleetdeck has today that runs *through the calling client* can be skipped without the server knowing:

- `grant_action` with `FLEETDECK_GRANT_CONFIRM=client-approval`: on 2026-12-14 a conversation in auto mode wrote a grant
  with no prompt (grant-action.md §9.4).
- `FLEETDECK_CONFIRM=client-approval` (window choice for `send_to_session`, the confirmation of `close_cli_window`): on
  2026-12-14 a conversation in auto mode called `close_cli_window` four times and no confirmation appeared on screen.
  The result's `confirmed: "the client reports the user picked it"` is the model's claim, not a check.

The checks that can't be skipped are the ones outside the conversation: the window's own permission prompt (enforced
by the grant hook's `ask`) and the desktop dialog (zenity, only on this computer's screen). This design adds a third:
an approve/deny button on the owner's phone, sent and read by the server itself. No model sits on that path, so none
can press the button or fake the answer.

**Enforcement stays where it is.** The grant hook in the window decides `allow`/`ask`/`deny`; out-of-band approval only
decides whether the server writes a live grant (or performs a close). It adds no new way to run anything.

## 1. Scope

| Action | Today | With out-of-band |
|---|---|---|
| `grant_action` (`git_push`) | off by default; `client-approval` opt-in, unverified | `FLEETDECK_GRANT_CONFIRM=out-of-band` (the value reserved since G15): the grant goes live only after Approve |
| `close_cli_window(force=true)` | confirmed by elicitation, desktop dialog, or (unverified) client-approval | always out-of-band when it is configured; refused without it unless the desktop dialog confirmed it (§8) |
| `close_cli_window` (no force) | same | out-of-band when the server would otherwise rely on client-approval |

Later candidates (each needs its own decision): more grant actions (`git_merge` into `main`, `gh pr merge`),
`open_cli_window` with a grant profile, `cancel_task`. **Not** in scope: window choice for `send_to_session` — it is
frequent (approval fatigue, §9) and reversible; it keeps the existing rules.

Rule for adding an action: it must be hard to undo, rare, and fully described by fields the server can show (§4).

## 2. Flow

```
desktop conversation ── grant_action(W, origin, X)            (or close_cli_window(W, force=true))
  │
  ▼
server: same checks as today (window open, pid/start time, grant profile, repo, remote)
        → writes request  <state>/approvals/<request_id>.json   status=pending, nonce, expires_at (+120 s)
        → Telegram sendMessage to the configured chat: what, where, expiry, match code, [Approve] [Deny]
        → starts the poller if it isn't running
  │
  ├── tool result: waits up to FLEETDECK_OOB_WAIT (default 45 s) for the answer; else returns outcome="pending_owner"
  │
  ▼
owner's phone: presses Approve (or Deny, or nothing)
  │
  ▼
server poller: getUpdates (long poll, outbound HTTPS only, no inbound port)
        → callback_query: chat id and user id match? nonce matches a pending request? not expired?
        → approved: re-check the target (same pid/start time, still eligible) → activate (grant live / window closed)
          denied / expired: no effect
        → answerCallbackQuery ("approved, valid until 23:40") + editMessageText (buttons removed, final state shown)
        → log line
  │
  ▼
conversation sees the outcome: in the waiting tool call, or later through deck_status / get_reply
```

The model never receives the nonce, the message id, or anything it could replay.

## 3. Request record and state machine

### 3.1 Record

`<state>/approvals/` (0700), one file per request `<request_id>.json` (0600), written atomically like grants
(grant-action.md §3.2). One store for every action:

```jsonc
{
  "v": 1,
  "request_id": "b3c1…",                      // uuid4, appears in tool results and logs
  "kind": "grant" | "close_window",
  "action": "git_push",                        // for kind=grant; the grant's own params below
  "params": {"remote": "origin", "remote_url_sha256": "9f2c…", "branch": "X", "force": false},
  "window": {"session_id": "…", "pid": 12345, "proc_start": 987654321, "name": "grant-test",
             "cwd": "/home/u/Projects/app"},
  "repo": "/home/u/Projects/app",              // kind=grant
  "force": false,                              // kind=close_window
  "match_code": "K7QD",                        // 4 chars, shown in the tool result AND on the phone
  "nonce_sha256": "…",                         // the nonce itself is only in the Telegram button
  "chat_id_sha256": "…",                       // which chat the request was sent to (not the id itself)
  "message_id": 812,                           // to edit the phone message later (not secret, not useful alone)
  "status": "pending",
  "created_at": 1765716000.0,
  "expires_at": 1765716120.0,                  // pending expiry, FLEETDECK_OOB_TIMEOUT (default 120 s)
  "decided_at": null, "decided_via": null,     // "telegram" | "timeout" | "restart" | "channel_error"
  "result": null                               // e.g. {"grant_id": …} or {"closed": true, "method": "sigterm"}
}
```

### 3.2 States

```
            ┌────────── Deny ─────────► denied      (terminal)
            │
pending ────┼── no answer by expires_at / server restart / channel error ─► expired   (terminal)
            │
            └── Approve ─► approved ──► used        (terminal)
                              │
                              └── grant not used within 600 s ─► expired
```

| State | Meaning | Who moves it |
|---|---|---|
| `pending` | sent, waiting for the owner; **no effect anywhere** (the hook never reads `approvals/`) | server, on creation |
| `approved` | owner pressed Approve; for `grant` the grant record is written live (grant TTL 600 s starts now) | poller |
| `used` | `grant`: the hook consumed the grant (seen in the grant log); `close_window`: the server closed the window | server (close), or server on reading the grant log (grant) |
| `denied` | owner pressed Deny | poller |
| `expired` | no answer in time, server restarted while pending, channel failed, or an approved grant ran out unused | server |

Transitions are one-way and done under a lock with an atomic rewrite; a second callback for the same request (double
tap, two devices) finds a non-pending state and is answered "already decided" with no effect.

For `close_window`, `approved` and `used` happen in one step: on Approve the server re-checks the window (same pid and
start time; not stopped on a permission prompt; for no-force, still idle) and closes it. If the re-check fails, the
request becomes `expired` with `result.reason`, and the phone message says it wasn't done and why.

### 3.3 Limits

- At most **one pending request per window** and **three in total**. A new request for the same window and kind
  replaces the pending one (old phone message edited to "replaced").
- After a **Deny**, the same window + kind can't be requested again for 2 minutes (the tool says so). Stops a
  prompt-injected conversation from repeating until the owner gives in.
- Records in a terminal state are deleted after 24 h (sweep on each new request and in `deck_status`).

## 4. The phone message

Plain text (no Markdown/HTML parse mode, so names can't inject formatting or links), `disable_web_page_preview`:

```
fleetdeck approval  K7QD
Action:   git push (one time, no force)
Window:   grant-test
Repo:     ~/Projects/app
Remote:   origin → github.com/owner/app
Branch:   feature-x
Approve by 23:32 · the grant then lasts 10 minutes
[ Approve ]  [ Deny ]
```

```
fleetdeck approval  M2PA
Action:   close window (force: interrupts work in progress; killed after 10 s)
Window:   grant-test · working
Folder:   ~/Projects/fleetdeck-hooktest/work
Approve by 23:32
[ Approve ]  [ Deny ]
```

- Fields: window name, repository (with `~`), remote name plus URL **host and path only** (no scheme user info, no
  token), branch, action, force or not, expiry as local time, and the match code. The tool result shows the same
  match code, so the owner can tell which conversation asked.
- Never shown: message bodies, prompts, the session id, tokens, the chat id, full remote URLs.
- Names are cut to 60 characters and control characters removed.
- After the decision the server edits the message: buttons removed, `✔ approved 23:30 — grant until 23:40` /
  `✖ denied` / `expired (no answer)` / `expired (server restarted)` / `not done: the window changed`.

## 5. Nonce and callback data

- Per request, a fresh nonce: `secrets.token_urlsafe(16)` (128 bits, 22 characters).
- Buttons: `callback_data = "fd1:a:<nonce>"` (Approve) and `"fd1:d:<nonce>"` (Deny) — 29 bytes, under Telegram's
  64-byte limit. `fd1` is the format version.
- The record stores only `sha256(nonce)`; the poller hashes the received nonce and looks it up among **pending**
  records. So: the approval of one request can't be used for another (different nonce); a used, denied or expired
  nonce does nothing; the request id (which the model sees) is not what the button carries.
- The poller also checks that the callback's `message.message_id` equals the record's `message_id`.
- Unknown or malformed callback data → `answerCallbackQuery("unknown or expired")`, no effect, a log line without the
  data.

## 6. Who may answer

- Configuration names **one private chat** (`chat_id`, the owner's user id with the bot) and, optionally, the owner's
  user id (`user_id`; defaults to `chat_id`, which is the same number in a private chat).
- A callback counts only if `callback_query.message.chat.id == chat_id` **and** `callback_query.from.id == user_id`.
  Anything else — other chats, groups, channels, forwarded messages, plain text messages, other update kinds — is
  ignored (offset advanced, no reply, one log line with the update kind only).
- Startup check: `getChat(chat_id)` must return `type == "private"`; a group or channel id is refused (a group lets
  other members press the button).
- `getUpdates` is called with `allowed_updates=["callback_query"]`.

## 7. Secrets

- Settings (new, separate from notifications — see §11):
  - `FLEETDECK_OOB=telegram` turns the channel on.
  - Bot token and chat id from a file, `~/.config/fleetdeck/oob-telegram.json`
    (`{"token": "…", "chat_id": 123, "user_id": 123}`), checked like settings profiles: owned by the user, not
    group/other readable or writable (0600), folder not group/other writable; otherwise refused with the reason.
  - Or from environment variables `FLEETDECK_OOB_TELEGRAM_TOKEN`, `FLEETDECK_OOB_TELEGRAM_CHAT_ID`
    (`…_USER_ID` optional). The file is preferred: environment variables end up in the MCP client's config file
    (e.g. `claude_desktop_config.json`) and in `/proc/<pid>/environ` of the server and its children.
  - The server strips `FLEETDECK_OOB_*` (like other `FLEETDECK_*`) from windows it opens (`_terminal_env`).
- Never output: not in tool results, `self_check`, the server log, the approvals log, exceptions or notices.
  `self_check` shows `oob: {"channel": "telegram", "configured": true, "bot": "@name_bot", "chat": "private",
  "poller": "idle|polling|error <kind>"}`.
- The token is part of every Bot API **URL**; `urllib` errors carry that URL. All Telegram calls go through one helper
  that catches every exception and reports only `http <code>` or the exception class — as the notification code
  already does (`_notify`).
- The record keeps `sha256(chat_id)` rather than the id, so a copied state folder doesn't reveal it.

## 8. Fallback when there is no answer or no channel

The rule: **out-of-band failing never falls back to a client-side check** (client-approval, or anything the calling
model reports). It falls back to the checks that happen outside the conversation:

| Case | `grant_action` | `close_cli_window` |
|---|---|---|
| channel not configured, or startup check failed | refused: `outcome: "oob_unavailable"` + "approve the push in the window's own prompt" (as `off` today) | desktop dialog if available (as `auto` today); else refused: "close the window yourself (/exit or close the tab)" |
| `sendMessage` fails | the request is `expired` (`decided_via: "channel_error"`); same as above | same as above |
| no answer by `expires_at` | `expired`; nothing written; the window will prompt when it tries to push | `expired`; window left open |
| poller error while pending (network, 409 conflict, 401 token revoked) | retries with backoff until the request expires; then `expired` with `channel_error` | same |
| server restarts while pending | on start, every `pending` record becomes `expired` (`decided_via: "restart"`); the phone message is edited to "expired (server restarted)" when the channel works | same |

So a grant is never written without a button press, and the window's own prompt (hook `ask`) remains the way to do
the action when phone approval isn't available.

`force=true` and out-of-band (the mitigation discussed in
[delegation-and-permissions.md](delegation-and-permissions.md#mitigation-refuse-close_cli_windowforcetrue-until-out-of-band-exists)):
once out-of-band exists, `force=true` needs either an out-of-band Approve or the desktop dialog — never client-approval.

## 9. Approval fatigue

- Only actions that are hard to undo (§1). Window choice, ordinary sends and non-force closes of idle windows that the
  desktop dialog can confirm stay off the phone.
- One grant covers one action once; no "approve all for an hour".
- Limits of §3.3 (one pending per window, three in total, 2-minute cool-down after Deny).
- The message states what is *irreversible* about it ("interrupts work in progress", "no force").
- Requests that arrive while one is pending for the same window replace it rather than stacking.

## 10. Polling

Two options were considered:

| | A. Background poller for the server's lifetime | B. Poll only while a request is pending (recommended) |
|---|---|---|
| how | a thread long-polls `getUpdates` (timeout 30 s) from server start to exit | the thread starts when the first request is created and stops when no request is pending (after one final `getUpdates` with the last offset to acknowledge) |
| network | one open request all the time | none while idle |
| conflicts | holds the bot's single `getUpdates` slot permanently; another consumer of the same bot gets 409 | only while a request is pending |
| late callbacks | answered "expired" at once | a press after the poller stopped is seen at the next start and answered "expired" then (Telegram keeps updates 24 h) |

Recommended: **B**, with `offset` kept in memory and, between runs, in `<state>/approvals/offset` (0600) so that old
callbacks are skipped after a restart (they would be answered "expired" anyway, since no record is pending).

Details:

- Long poll with `timeout=30` and an HTTP timeout of 40 s; on error, backoff 2 → 4 → … → 30 s.
- `409 Conflict` (another `getUpdates` consumer or a webhook set on the bot) → poller state `error conflict`; pending
  requests expire with `channel_error`; `self_check` says "another program uses this bot; use a dedicated bot". The
  server never calls `deleteWebhook` (that could break the other program).
- `401` → `error unauthorized`, same handling.
- The poller is a daemon thread of the MCP server process. When the client closes the server, polling stops; pending
  requests are expired at the next start (§8).

## 11. Returning the outcome to the conversation

Two options:

| | Wait in the tool call | Return `pending` at once |
|---|---|---|
| conversation | gets `granted: true` in the same call if the owner is quick | must call again to learn the outcome |
| risk | the client's tool-call timeout (~60 s observed for Desktop) must not be hit | none |

Recommended: **wait up to `FLEETDECK_OOB_WAIT` seconds (default 45, max 55, kept below the client timeout), then
return `outcome: "pending_owner"`** with `request_id`, `match_code`, `expires_at` and a `next_step`: "the owner was
asked on their phone; check deck_status or get_reply later; don't call grant_action again". During the wait the tool
holds no lock and the poller does the work.

Later checks:

- `deck_status` rows get `approval: {"request_id", "kind", "status", "match_code", "expires_in_s"}` while a request
  for that window is pending or was decided in the last 10 minutes (only when there is one, like `grant`).
- `get_reply` adds the same when a decision happened during the reported turn.
- No separate status tool at first (open question 6).

The tool's docstring says: the outcome comes only from the server; never tell the window it was approved unless the
result or `deck_status` says `approved`.

## 12. Threat model

| Threat | Effect | Covered by | Limit |
|---|---|---|---|
| Prompt-injected **conversation** asks for a grant or a forced close | a phone message the owner didn't expect | the owner denies; cool-down; match code ties it to a conversation | the owner can approve carelessly → one push of one branch (no force), or one close (conversation saved) |
| Model in a conversation in auto mode | can call the tool, can't press the button | the button is outside the conversation | — |
| **Telegram account takeover** (SIM swap, stolen session) | attacker can press Approve on requests that a model created | needs a pending request to exist; bounded effect; GitHub branch protection | not covered beyond that — recommend Telegram 2FA (cloud password) and a passcode lock |
| **Bot token leaked** | attacker can call `getUpdates` (steal the owner's callbacks: denial of service, not approval), send messages as the bot (fake requests: pressing them does nothing, the nonce is unknown to the server), and **edit the bot's messages** (show different text above a real request's buttons) | callback must come from the owner's user id in the owner's chat; the approval approves the record's params, not the displayed text | an attacker could mislead the owner into approving a real request by rewriting its text — the match code in the tool result helps; revoke the token with BotFather on suspicion |
| **Same-account process** | can read the token file, write grant files directly, or just run `git push` | not covered (as for grants, grant-action.md §5) | out-of-band guards against models, not local malware |
| Replay of an old approval | — | per-request nonce, one-way states, `message_id` check | — |
| Another chat or group member presses the button | — | chat id + user id check; startup refuses non-private chats | — |
| Phone message content leaks (Telegram servers, notifications on a lock screen) | repo path, branch and window names leave the machine | minimal fields; no message bodies | owner's choice to use Telegram; recommend hiding notification previews |
| Channel down at the wrong moment | the action needs the window's own prompt or the desktop dialog | fallback rules (§8) | — |

## 13. Relation to existing settings

- `FLEETDECK_GRANT_CONFIRM=out-of-band`: reserved since G15, refused until built (`state.GRANT_CONFIRM_RESERVED`).
  When built it becomes a normal value; `auto` could later mean "out-of-band if configured, else off" (open
  question 3). `client-approval` stays opt-in with its warning.
- `close_cli_window`: new setting `FLEETDECK_CLOSE_CONFIRM` = `auto` (default: out-of-band if configured, else today's
  order without client-approval for `force`) | `out-of-band` | `legacy` (today's behavior). Open question 4.
- **Reuse of `FLEETDECK_TELEGRAM_*` (notifications): not by default.** Reasons:
  - the notification bot may already be read by something else (e.g. a Claude Code Telegram channel plugin polling
    the same bot) → `getUpdates` conflicts (409), and fleetdeck would swallow that program's updates or vice versa;
  - the notification chat may be a group; approvals must go to a private chat;
  - notifications are send-only; approvals give the bot holder the power to approve, so the token deserves a 0600 file
    rather than the MCP client's config.
  The Telegram request builder and the secret-free error reporting from `fleetdeck/notify.py` are reused as code.
  Allowing the same bot by explicit opt-in (`FLEETDECK_OOB_TELEGRAM=reuse-notify`) is open question 2.
- ntfy (named in G17) is left out of the first version: buttons need an endpoint the server can receive on (inbound
  port or a public relay), which this design avoids.

## 14. Implementation order

1. `fleetdeck/approvals.py` (standard library only): record store (create, atomic transition, sweep, expire-all on
   start), nonce and callback-data parse/format, message rendering, limits (§3.3).
2. Telegram client: `sendMessage` with `reply_markup.inline_keyboard`, `getUpdates`, `answerCallbackQuery`,
   `editMessageText`, `getMe`, `getChat` — one call helper that never lets the token reach a log or exception text.
3. Poller (option B) and callback handling (§5, §6), offset file.
4. Configuration: file and environment loading with permission checks; `self_check.oob`; `_terminal_env` strip.
5. `grant_action` with `out-of-band`: request → wait → result; activation writes the grant with
   `approved_via: "out-of-band"`; `deck_status` / `get_reply` `approval` key; README, snapshot.
6. `close_cli_window`: out-of-band path and `FLEETDECK_CLOSE_CONFIRM`; re-check before closing.
7. Docs: README (setup, privacy, threat summary), grant-action.md G17 → built, ROADMAP.

## 15. Test plan

Without a real bot (unit tests, CI):

- Store: create/transition/sweep; transitions are one-way under concurrent callers (threads); expire-all on start;
  files 0600, folder 0700.
- Callback data: well-formed, wrong version, wrong length, unknown nonce, nonce of a used/denied/expired request,
  nonce of request A with `message_id` of request B → no effect.
- Who: callback from another chat id, another user id in the right chat, a group chat → ignored; `getChat` returning
  `group` → refused at startup.
- Telegram stubbed (like `tests/test_notify.py`): request bodies (keyboard, no parse mode, no secrets in text);
  `getUpdates` sequences → approve, deny, timeout, double tap, 409, 401, network error with backoff; offset handling.
- Secrets: token and chat id appear in no log line, result, exception text or `self_check` output (search every
  captured string, as the notify test does).
- Fallback table (§8) row by row, including "never falls back to client-approval".
- `grant_action`: wait returns `granted` when approval arrives within the wait; `pending_owner` otherwise; grant record
  written only after approval; the hook ignores `approvals/`.
- `close_cli_window`: approval re-checks pid/start time and state; a window that started waiting on a permission
  prompt meanwhile is not closed.
- Snapshot of tool descriptions.

With a real bot (after the owner sets it up — needs approval to create the config file):

1. `self_check` → `oob.configured: true`, `chat: private`, no secret in the output.
2. `grant_action` in a disposable window with the grant profile and a local bare remote (as grant-action.md §9.3):
   Approve on the phone → `granted`; the push runs without a prompt; grant log `allow`.
3. Same, Deny → no grant; push prompts in the window.
4. No answer → `expired` after 120 s; message edited.
5. Press Approve twice / on an old message → "already decided" / "expired".
6. Restart the MCP server while a request is pending → `expired (server restarted)`.
7. Stop the network (or revoke a test token) → fallback message; nothing written.
8. `close_cli_window(force=true)` on a disposable busy window → phone approval → closed; Deny → left open.

## 16. Open questions

1. Is Telegram the only channel for the first version, or is ntfy needed (which needs an inbound endpoint or relay)?
2. A dedicated approval bot (recommended), or allow reusing the notification bot by explicit opt-in?
3. Default of `FLEETDECK_GRANT_CONFIRM` once built: stay `off` until the owner switches, or `auto` = out-of-band when
   configured?
4. `close_cli_window` without force: phone approval too when the server would otherwise rely on client-approval, or
   only `force=true`? (§1 proposes both; fatigue vs. protection.)
5. Timeouts: pending expiry 120 s and tool wait 45 s — right for the owner's habits?
6. Is a dedicated `approval_status(request_id)` tool wanted, or are `deck_status` / `get_reply` enough?
7. Should a Deny also notify the conversation's window (e.g. via `send_to_session`)? Proposed: no — the conversation
   learns it from its own tool result / `deck_status`, and approvals and messages stay separate (G13).
8. Should approval also work through Remote Control in the Claude app instead of Telegram (no third-party channel)?
   Not possible today as far as known: the server can't put a button there.
9. Which other actions join later (merge to `main`, `gh pr merge`, `open_cli_window` with a grant profile)?
