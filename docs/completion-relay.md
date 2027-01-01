# Completion relay — design

Status (2027-01-01): **both sides are built.** The relay server ([relay/](../relay/README.md)) is deployed in the owner's
account; fleetdeck's side (`fleetdeck/relay.py`) is off by default. Both have been used together in a
real chat. The owner's decisions are in §14.

Seen in real claude.ai chats (owner's tests, 2027-01-01):

- With the timer PoC (since deleted, Worker and code; the code is in commit 5acfd28): a
  180-second wait became a background task, and the chat reported the result with no message from the user. When the Worker
  was deleted during a wait, the app stopped tracking the task and told the chat.
- With the deployed relay and hand-made signals: a wait of more than 20 minutes ended with `state: done`, the chat went on
  with no message from the user, and then called the local `get_reply` successfully.
- With both sides: a chat went on about 4 seconds after the work ended.
- **But the chat of the hand-made signals was seen awake only about 12 minutes after the signal.** The cause is unknown, and so is whether opening
  the app played a part. When the wait started, the app said that a chat that has been quiet for a while may not fetch the
  result until the user writes again. So nothing here may assume that the chat wakes within seconds.
- Waking by the client's own scheduling tool arrived within a minute of the set time, 3 times out of 3. It is the
  recommended companion for long work (§11).

**Not verified:** cancelling from a chat, and how often the model waits without being told.

Goal: when a window or task that a claude.ai chat started through fleetdeck finishes (or stops for the user), that chat
continues by itself, without the user asking "is it done?".

Non-goals: sending instructions, answers or approvals through the relay; controlling the computer from outside; a relay
service shared by several users.

Cloudflare, Claude and MCP facts below were read on 2027-01-01; sources are in §15.

## 0. Why a relay

fleetdeck can't do this by returning a task itself. A server from `claude_desktop_config.json` doesn't get MCP tasks,
and in the cloud only claude.ai connectors do [C1]. A connector must be reachable from Anthropic's servers [C2], and
fleetdeck is a local stdio server that should stay that way. So something public has to hold the task, and the local
side has to tell it when the work is over.

## 1. Structure

```
claude.ai chat                     relay (the user's own Worker)            this computer
─────────────                      ─────────────────────────────            ─────────────
send_to_session ───────────────────────────────────────────────────────────► fleetdeck: deliver, start watch
      ◄──────────────── result + relay {watch_id, after, next_step} ──────── register watch ──► relay
wait_for_completion(watch_id) ───► task (working)
   (turn ends)                     ◄────── heartbeat every 5 min, state changes ── watch thread (polls every 5 s)
tasks/get … working
                                   ◄────── state: done ────────────────────── turn ended
tasks/get … completed ◄──────────
   (chat wakes)
get_reply(watch_id=…) ─────────────────────────────────────────────────────► reads the answer from the transcript
```

1. fleetdeck only makes outbound HTTPS requests. Nothing connects to the computer.
2. The relay knows that *some* watch reached *some* state at a time. It never gets instructions, answers, paths, or
   window, session or machine names.
3. The chat waits on the relay and reads the real result locally.

### 1.1 Where this differs from the proposed structure

The proposal holds. Four points need changing:

| Proposed | Change | Why |
|---|---|---|
| The relay stores only watch_id, state and time | Also a sequence number, a lease end, a hard end, and which waits were cancelled | Without the sequence number a repeated wait can't tell an old stop from a new one (§4); without the lease a switched-off computer leaves the task running (§6). None of them says anything about the work |
| The chat reads the result with `get_reply` | `get_reply` needs a `watch_id` argument, and `run_task` results come from `get_task` | `get_reply(cli_session_id)` answers the **last** message sent to the window. After two instructions in a row, waking for the first would return the state of the second (§5) |
| The watch follows today's notify rules | The relay gets its own time limit, and works with no notify backend configured | At 3600 s every longer job would wake the chat only to say "still running"; today no watch starts at all without a backend (§6.3) |
| Signals are signed | Agreed, but the connector side needs a key too | An unguessable watch_id alone leaves the URL open to anyone who learns it, and it appears in chat history (§7) |

One risk can't be designed away: after waking, the chat needs fleetdeck's local tools. If the Desktop app or the computer
is off, the chat wakes but can't read the answer. With the app running, a woken chat can call local fleetdeck (seen twice).

## 2. What can be reused

This was the plan. Built differently: the relay has its own watches in `fleetdeck/relay.py` and `notify.py` is unchanged, so that
neither can disturb the other and their limits are separate (owner, 2027-01-01). The adapter calls are reused.

| Piece | Today | For the relay |
|---|---|---|
| `_watch_window_loop`, `_watch_task` (`notify.py`) | Yield `waiting_for_user`, `waiting_for_startup_prompt`, then one end event | **Reuse.** Add a "working again" event when a wait ends |
| `reply_progress`, `window`, `task_status` (adapter) | One look at the state, no waiting | **Reuse unchanged.** Background work that outlives a turn is already handled |
| `_start_watch`, `_run_watch` | Start only with a notify backend; send each event once | **Change.** Start when notify *or* the relay is on; give each event to both |
| Watch key `msg:<sid>:<int(sent_at)>` | Two messages to one window within a second share a key; the second isn't watched | **Change.** Use the watch_id as the key's last part |
| `_post` (urllib, 10 s timeout) | One try, outcome logged without URL | **Reuse**, with retries (§6.2) |
| Webhook backend (`_build_webhook`) | Sends window name, title, message, session id; static bearer token; one try | **Don't reuse.** Its payload is what the relay must not receive, and it has no signature, order or retry |
| `FLEETDECK_APPROVAL_CONFIG` pattern ([oob-approval.md §7](oob-approval.md#7-secrets)) | 0600 file, owner checked | **Reuse** for the relay's URL and key |
| PoC `server.js` | MCP 2026-07-28 over HTTP, task results, legacy `initialize`, masked logging | **Reuse** the protocol layer |
| PoC `task-id.js` | State inside the task ID | **Drop.** It works for a timer only; a real completion needs storage |

## 3. Data

**watch_id**: `w_` + 32 hex digits (128 random bits, `secrets.token_hex(16)`), made by fleetdeck for each piece of work.
Not derived from the session id, so it says nothing about it. fleetdeck keeps the mapping to the session or task.

**Watch** (one row in the relay):

| Field | Meaning |
|---|---|
| `watch_id` | key |
| `seq` | number of the last accepted signal, from 1 |
| `state` | see below |
| `changed_at` | when the relay accepted the last state change (relay clock) |
| `lease_until` | fleetdeck is presumed gone after this (relay clock) |
| `ends_at` | hard end, set at registration |
| `delete_at` | when the row and its waits are deleted (§10) |

**Waits**, one row per task: `task_id`, `watch_id`, `after`, when it was created, and when and with what outcome it ended
(no outcome = cancelled). Deleted with the watch.

| State | Kind | From the local event |
|---|---|---|
| `working` | open | registered, or working again after a stop |
| `needs_user` | open, wakes the chat | `waiting_for_user` |
| `needs_user_startup` | open, wakes the chat | `waiting_for_startup_prompt` |
| `done` | final | `done` |
| `failed`, `cancelled` | final | `run_task` outcomes |
| `interrupted`, `prompt_refused`, `window_closed` | final | same names |
| `timeout` | final | the relay time limit passed; the work may still be running |

`lost` is not stored: the relay reports it when `lease_until` has passed in an open state (§6.1).

The relay's answers to the chat are fixed sentences chosen by state. fleetdeck can't send free text, so a stolen
signal key can't be used to put words in front of the model.

## 4. Protocol

### 4.1 fleetdeck → relay

`POST /v1/signal` with `{watch_id, seq, state, lease_s, max_s}`, and `POST /v1/heartbeat` with `{watch_ids: […], lease_s}`
(one request per server process, whatever the number of watches). Both are signed (§7.2).

Rules, applied in one storage transaction:

- Unknown `watch_id` → create it, whatever the state. A `done` that overtakes the registration still counts.
- `seq` not higher than the stored one → ignore, answer 200. This covers retries and late arrivals.
- Stored state is final → ignore, answer 200. **The first final state wins.**
- Otherwise store the state and renew the lease.
- `lease_s`: 900 if left out, at most 3600. `max_s`: 21600 if left out, at most 6 days, used only at registration. Anything
  higher is refused (400), not lowered silently.
- A body with any other field is refused (400), so names or text can't be sent by mistake.
- At most 1,000 stored watches; a new one beyond that gets 429.

Reply to a signal: `{accepted, seq, state, waiting}`, with the stored values. `waiting` says whether a wait is still open,
so fleetdeck can show a forgotten one (§8). Reply to a heartbeat: `{known: [{watch_id, state, waiting}], unknown: [ids]}`,
so fleetdeck can register again what the relay doesn't know. A heartbeat never shortens a lease.

### 4.2 Chat → relay

One tool, `wait_for_completion(watch_id, after=0)`, annotated read-only.

| Situation when called | Answer |
|---|---|
| Final state already stored | A normal result at once, no task. **Completion before the wait is not a special case** |
| `needs_user*` with `seq` > `after` | The "needs the user" result at once |
| Lease expired | The "lost" result at once |
| Hard end passed | The "timeout" result at once |
| Open otherwise | A task, `working`. Task ID = `t_` + 32 random hex digits; the watch_id isn't in it |
| 20 waits already made on this watch | A tool error |
| Unknown or deleted `watch_id` | A tool error saying so, and to check with fleetdeck's own tools |
| Client didn't declare tasks | The current state at once, and "this chat can't be woken; check with get_reply later" |

`tasks/get` applies the same rules to the stored row: the task is `completed` as soon as one of the first four holds,
else `working`. Every outcome, `lost` included, is `completed` with a tool result: the specification reserves `failed`
for JSON-RPC errors [M1]. A finished task must not change afterwards, so the relay stores the outcome with the task ID
when it first reports it.

`after` makes a repeated wait useful. Each result carries its `seq`; passing it back means "wake me for something newer".
Final states ignore `after`.

`tasks/cancel` ends **this wait only**: the task becomes `cancelled`, the watch and the work go on. The text says so, so
the model doesn't tell the user that the work was stopped.

`pollIntervalMs`: 10000, then 30000 after 10 minutes. In the cloud, checks slow to that pace anyway [C1]. The signal reaches
the relay within about 5 s of the end. When the chat notices it is up to the client: about 12 minutes were seen once, and a
quiet chat may wait for the user's next message.

## 5. Order and overlap

| Case | What happens |
|---|---|
| Work ends before the wait is called | The wait returns the final state at once (§4.2) |
| Work ends inside the tool call (`wait_reply_seconds`) | The result has the answer and no `relay` key, so nobody waits. The relay still gets `working` and then `done`: registration starts with the work, not when the call returns, so that the result can say whether it succeeded |
| The same signal arrives twice, or an old one late | Ignored by `seq` |
| Two waits on one watch (the model repeats the call, or two chats) | Separate task IDs, both end. Harmless |
| Two instructions to one window | Two watches, two watch_ids, each with its own end |
| The second instruction is taken into the running turn | Both watches may end on the same turn end, so the chat wakes twice. Both answers are then the same text; `get_reply` should say so |
| The user types in the window first | `interrupted`, as today |

Two instructions in a row need local changes, because today's lookups assume one:

- `get_reply(watch_id=…)` uses the watch's own anchor instead of "the last message".
- `_reply_scan` searches backwards for a message with the same first 200 characters. Two instructions that start alike
  (a repeated template) both match the later one. A relay watch takes the first record since it was sent that has the
  **whole** text, keeps that record's id from then on, and skips records that other watches have, finished ones included
  (`ReplyAnchor.exact`). A message that arrived with a changed text (the helper session can do that) isn't watched.
- The usual scan reads the last 4 MB of a transcript. Hours of work can write more, so a relay watch reads further back
  until it finds its instruction (at most 256 MB), and re-reads a transcript that takes long to scan less often.
- Relay watches are kept by watch_id, not by the notify watches' key, which two messages within a second share (§2).

If a chat sends several instructions before waiting, it should wait on each watch_id. Waiting only on the last would miss
an earlier one that stops for the user.

## 6. No task may run forever

### 6.1 Two ends, both checked when the relay is asked

- **Lease**, 15 minutes, renewed by a heartbeat every 5. Two lost heartbeats are tolerated. When it runs out in an open
  state, the wait ends as `lost`: "No signal from the computer for 15 minutes. The work may still be running or may have
  finished. Try get_reply; if it isn't available, tell the user."
- **Hard end**, `max_s` from registration, whatever the heartbeats say.

Both are compared with the clock on each `tasks/get`, so they don't depend on a timer firing. An alarm is used only to
delete old rows.

| Event | Detected by | The chat hears |
|---|---|---|
| Computer off, asleep, or offline | lease | `lost`, within 15 min + one check |
| Desktop app or fleetdeck restarted | phase 2: lease. Phase 4: the watch is resumed, nothing is lost | `lost`, or the real end |
| Window closed | the watch, at once | `window_closed` |
| One signal fails to send | retry (§6.2) | the real end, a little later |
| The relay can't be reached for long | retries until the hard end | `lost` from the relay's side; the final state is stored when it gets through |
| Relay deleted or its daily limit used up | Claude's own checks fail | "tracking stopped after failed status checks" [C1]; seen with a deleted Worker |

There is no "stopping" signal: on SIGINT/SIGTERM the server ends at once by design (`_die_by_signal`), and a computer
that loses power couldn't send one. The lease covers every such case with one rule.

After `lost`, the computer may come back. Heartbeats then renew the lease and the final state is still accepted. The old
task stays as reported, but a new `wait_for_completion` on the same watch_id works. The result text mentions this only
after `get_reply` has said the work is still running, so the model doesn't loop on a computer that is off.

### 6.2 Sending

**Tool calls never wait for the network.** They add the watch to a list; one background thread per server process looks at
all watches every 5 s and does all sending, registration included. The result's `relay.status` says how far it got:

| `status` | Meaning | The model is told to |
|---|---|---|
| `registered` | the relay has answered | wait |
| `registering` | the answer isn't there yet, usual with `wait_reply_seconds=0` | wait; if the relay doesn't know the watch_id, try once more |
| `unavailable` | sending has failed | not wait; schedule a check, or tell the user |
| `not_watched` | 100 watches are open already, or the message arrived with a changed text | check later |

Retries: after 2, 5, 15, 30, then every 60 s, for the relay as a whole and not per watch. Only the newest state is sent. A
3xx, or a 4xx other than 429 (wrong key, clock or address), is tried again every 5 minutes and shows in `self_check`; a 400
concerns one message and is dropped. Redirects are never followed, and an answer without the stored `seq` counts as a failure:
it came from something else than the relay. A watch is given up a day after its hard end, when the relay would have deleted it too.

If a heartbeat's answer lists a watch as unknown, it is registered again with its present state and the remaining time.

### 6.3 Relation to the notify limits

| Setting | Today | With the relay |
|---|---|---|
| `FLEETDECK_NOTIFY_TIMEOUT` (3600 s) | Ends the watch with a `still running` notice | Unchanged: notify watches and relay watches are separate |
| `FLEETDECK_RELAY_TIMEOUT` (new, 21600 s, max 6 days) | — | Hard end for relay watches. Below Claude's seven-day tracking limit [C1] |
| `FLEETDECK_NOTIFY_MAX_WATCHES` (20) | New work isn't watched beyond it | Unchanged. Relay watches have their own limit, 100 per server process |
| Background work after a turn (up to 3600 s more) | Extends the watch | Waited for until the hard end already registered |

## 7. Authentication

Two directions, two secrets. Neither can do the other's job: the connector key can't report a completion, and the signal
key can't read or wait.

### 7.1 Connector → relay

| Option | Setup | Risk |
|---|---|---|
| A. None, unguessable watch_id only | none | Anyone with the URL can call the Worker and use up the daily limit. A watch_id seen in a shared chat or a log shows that watch's state and times. The MCP specification says servers should authenticate |
| **B. Static key in a header (chosen)** | Paste one key when adding the connector: **API key**, sent as `Authorization: Bearer`. Officially supported for custom connectors on all plans [C3] [C4] | The key is held by Claude. It can't tell users apart, which is fine for a relay with one owner. On Team and Enterprise an Owner enters it for everyone in the organization, so every member could wait on a watch_id they know |
| C. OAuth | A sign-in page, token storage (KV) and a library, or an outside identity provider | Most secure, and needed for a shared service. Much more code to keep safe for a relay that stores only states |

Chosen: **B plus the unguessable watch_id**. The key is compared in constant time, accepted only in the
`Authorization` header, never in the URL [C3]. A missing or wrong key gets 401 before any storage is touched. Claude
can't change a connector's key in place: remove the connector and add it again [C4].

If either key of §7 is missing, shorter than 32 characters, or the same as the other, the relay answers **every** request
with 503. It can't come up open by mistake.

The MCP Tasks specification asks for an authorization check on each task request and for task IDs that can't be guessed
[M1]; B does both, with "the owner" as the only identity.

### 7.2 fleetdeck → relay

| Option | For | Against |
|---|---|---|
| A. Bearer token | Simplest | The secret travels with each request; a captured request can be changed and sent again |
| **B. HMAC-SHA256 (chosen)** | In Python's standard library and in Workers' Web Crypto. The secret never travels; body and time are covered | Both sides hold the same secret. The computer's clock must be roughly right |
| C. Ed25519 | The relay holds only a public key, so a leak there can't forge signals | Python's standard library has no Ed25519, so a new dependency. Little gain: whoever controls the relay can report anything anyway |

Signature: HMAC over `v1`, the unix time in seconds, the method, the path and the SHA-256 of the body in hex, joined by
`\n`. The HMAC key is the secret's text as it is, not decoded from hex. Headers: `X-Fleetdeck-Timestamp: <unix time>` and
`X-Fleetdeck-Signature: v1=<hex>`. The relay refuses a time more than 5 minutes off; if the signature itself is right, the
401 says `stale` and gives `server_time`, so that `self_check` can name a wrong clock. A replay inside that window is
stopped by `seq` for signals; a replayed heartbeat can extend a lease by at most those 5 minutes.

### 7.3 What a leak gives

| Leaked | Consequence | Action |
|---|---|---|
| Relay URL | Refused requests that still count toward the daily limit | Rename the Worker |
| Connector key | With a watch_id: its state and times. Without: nothing | Replace both keys' values, re-add the connector |
| Signal key | False states for a known watch_id, or junk watches. A false `done` makes the chat call `get_reply`, which shows the truth | Replace it |
| Cloudflare account | The relay can send the chat any text as a tool result | As with any connector; treat the account accordingly |

Keys are made locally (32 random bytes each). In the Worker they are secrets, not configuration. Locally, fleetdeck reads
`SIGNAL_KEY` from the file made for the deployment, `~/.config/fleetdeck/relay-secrets.env` (0600, owner checked), so the key
isn't copied; the URL is in `FLEETDECK_RELAY_URL`. Logs on both sides follow the present rule: state and
outcome, never URL, key or full watch_id.

## 8. Getting the model to wait

Two calls are needed, and the second belongs to another server. Forgetting it is the most likely failure, and nothing
breaks visibly when it happens. Four measures:

**1. In the result**, where the model is looking when it matters. Only when registration succeeded and the work isn't
finished:

```jsonc
"relay": {
  "status": "registered",                      // §6.2
  "watch_id": "w_…",
  "after": 0,
  "read_with": "get_reply(watch_id=…)",        // get_task(task_id=…) for run_task
  "next_step": "Not finished. Now call wait_for_completion(watch_id, after) on the completion relay connector, tell the
                user you will report when it finishes, and end your turn. Don't poll meanwhile. The chat may notice the
                end late, or only when the user next writes, so don't promise a time. If the work may take long and you
                have a tool that schedules a later message or check in this chat, also schedule one …"
}
```

**2. No contradicting advice.** Today's `reply_note` ("Fetch the finished answer later with get_reply") and the
`run_task` description ("call get_task … repeatedly") point the other way. They stay as they are, and the server
instructions say that `relay.next_step` comes first.

**3. Server instructions**, added only when the relay is on: a result with `relay` isn't complete until
`wait_for_completion` has been called; after waking, read the answer with `read_with`; the relay's result is a signal,
not the answer. The relay's own tool description says the same from its side.

**4. Making it visible** (not built). `deck_status` shows `relay: waiting | not_waited | off` per window, from the `waiting` flag in
signal replies. When a watch ends and nobody waited, the configured notify backends still tell the user.

Results by state, as the relay words them:

| State | Text tells the model to |
|---|---|
| `done` | read the answer with `read_with` and report it |
| `needs_user` | tell the user to approve, deny or answer **in that window**; never do it for them; then wait again with `after=<seq>` |
| `needs_user_startup` | the same, and that it is a guess: the window may be stopped on a startup question |
| `failed`, `cancelled`, `interrupted`, `prompt_refused`, `window_closed` | read what there is, report it, don't resend on its own |
| `timeout` | look once with `read_with`; the work isn't watched any more |
| `lost` | see §6.1 |

## 9. Stops that need the user

The tasks extension has `input_required` for this. **Not used**, for two reasons:

- It can't be relied on: questions can't be answered in Cowork or in scheduled work, and in such places the question
  cancels the task [C1].
- It would be the wrong place to answer. fleetdeck never sends an approval on the user's behalf; a person confirms in the
  window. A form in the chat would look like an approval and do nothing.

So the **wait ends** with "needs the user", and the **watch goes on**. The chat tells the user, calls the wait again with
`after=<seq>`, and wakes next for the real end or for a new stop.

To avoid a wake for each prompt the user is already answering at the computer, fleetdeck sends `needs_user` only after the
window has been waiting for **30 s**. The relay has no such delay of its own. Notify backends keep their present timing.
When the window works again, `working` is sent, so a wait that starts after the approval doesn't report an old stop. If the
transcript went on between two looks, the window was answered and has stopped again: that counts as a new stop. A stop that
the tool result itself reports (`reply_status: waiting_for_user`) isn't signalled, since the chat already knows. If earlier work
in the window waits for the user while the instruction is still queued behind it, `needs_user` is sent too.

After a restart of fleetdeck, a prompt that is still open is signalled once more, so the chat can wake a second time for the
same stop. That is accepted: whether the first signal led to anything can't be known, and telling twice is better than never.

A window in manual mode can still stop many times. Each stop costs one wake, that is, one model turn. That is the price
of an accurate report; if it annoys in practice, add a per-call choice to wake only at the end.

## 10. Storage

One user, at most some dozens of open watches, one check every 10–30 s for each, and a rule that needs
read-compare-write ("higher seq, not final").

| | Durable Objects (SQLite) | KV | D1 |
|---|---|---|---|
| Consistency | Strong; one object handles requests one at a time [S1] | Eventual: changes can take 60 s or more to be seen elsewhere, and no atomic operations [S3] | Strong on the primary; one database is itself one Durable Object [S5] |
| Free plan, per day | 100,000 requests; 5 million rows read; 100,000 rows written; 13,000 GB-s [S2] | 100,000 reads; **1,000 writes** [S4] | 5 million rows read; 100,000 rows written [S6] |
| Deleting old rows | Alarm inside the object, at least once, with retries [S7] | Expiry per key | Needs a cron trigger |
| Setup for each user | A class in the Wrangler file | Create a namespace | Create a database, apply a schema |

**Recommended: Durable Objects, one object per deployment**, with a small table of watches. KV fails on the main point: a
`done` could stay unseen for a minute, and an older write could hide it. D1 would work, with more setup and no gain.

One object and not one per watch: a deployment has one owner, so the load is far below the 1,000 requests per second an
object can take [S8]; one heartbeat covers all watches; one alarm cleans up; and even an object that never slept would
use about 11,000 GB-s a day (128 MB × 86,400 s), inside the free 13,000. An idle object that may hibernate isn't billed
for duration [S2], so the real figure is much lower. The object must keep nothing only in memory.

**Daily use**, counted from the intervals in §4.2. A one-hour wait is about 160 checks: one Worker request and one
object request each. The Workers free plan also allows 100,000 requests a day [S9]. That is roughly 600 one-hour waits a
day. The extreme, 20 waits running all day, is about 58,000 requests plus 288 heartbeats. If the limit is reached,
Cloudflare refuses requests until 00:00 UTC and §6.1's last row applies.

Rows are deleted 24 hours after the final state or the hard end. Claude asks for at least one hour [C1].

## 11. Off by default, one relay per user

- Nothing changes without `FLEETDECK_RELAY_URL`: no requests, no files, no new result keys, no new instruction text. The tool
  snapshot differs only in the optional `get_reply(watch_id=…)` and `self_check` → `config.relay`. A wrong address, or a key
  file that is missing or readable by others, counts as off, and `self_check` says why.
- `notify=false` on a call also skips the relay. No extra argument.
- Each user deploys their own Worker from `relay/` in the repository (not in the Python package). No shared public relay:
  it would make this project the keeper of other people's activity times, and would need OAuth.
- Setup: make two keys in a local file, deploy with that file so that code and secrets arrive together, add the connector
  with its key, set `FLEETDECK_RELAY_URL` for the fleetdeck server and restart it. Steps:
  [relay/README.md](../relay/README.md). A helper (`fleetdeck-mcp relay-setup`) isn't built.
- `self_check` → `config.relay`: on/off and why, last signal outcome and time, clock difference. No URL.

**With the relay, for work that may take long**: also use the client's scheduling tool if it has one, for example 20 minutes
ahead, with a message that makes the `read_with` call. The relay usually tells the chat, and the scheduled check catches the
cases in which a quiet chat doesn't look. The result text and the server instructions say so.

**Without the relay** (not set up, unreachable, or the client has no tasks), in this order:

1. Work that may be short: `wait_reply_seconds` / `get_reply(wait_seconds=…)`, as today.
2. If the client has a tool that schedules a later message or check, use it: for example after 5, 15 and 45 minutes, then
   ask the user. fleetdeck has no such tool (`send_later` isn't one of its tools); the text should describe the kind of
   tool and not a name.
3. Notify backends, so the user hears it and tells the chat.
4. Otherwise say plainly that the chat won't notice, and that the user should ask later.

## 12. Plan

Each phase is usable, or can be dropped, on its own. "Owner" steps need a deployment or a sign-in.

| Phase | Build | Test |
|---|---|---|
| **0. Check the assumptions** (partly done) | Nothing in fleetdeck | Owner, in real chats: (a) a chat with **both** local fleetdeck and the connector wakes and then calls a local tool: **worked**, after a "tracking stopped" notice. (c) a wait of 10 minutes or more that completes normally: **worked** (over 20 minutes), noticed about 12 minutes late. Still open: (b) the same with the Desktop app closed, and from the phone; (c) for 2 hours; (d) stop the task from the chat; (e) two waits at once |
| **1. Relay** (built and deployed) | `relay/`: PoC protocol layer, the object, signatures, connector key | `npm test` in `relay/` with a fake clock: signal order, every end, lease and hard end, keys, wrong time, replay. `scripts/smoke.js` against the local Workers runtime, later also against the deployed relay |
| **2. Signals and reading** (built) | `fleetdeck/relay.py` beside `notify.py`; registration, heartbeat, retry; 30 s rule; `get_reply(watch_id)` with a pinned anchor; result and instruction texts | `tests/test_relay_client.py`: a fake relay, and the real relay code in Node: lost, doubled and late signals, relay down or hanging, wrong clock, messages with the same opening, and that nothing but the §3 fields leaves. A disposable real window against a fake relay: done, two instructions in a row, a permission prompt, window closed. Owner: one real window with the deployed relay |
| **3. Visibility** (`self_check` built) | `deck_status`, notice when nobody waited, `relay-setup` | Unit tests. Owner: 10 ordinary requests in new chats, counting how often the model waits without being told. Below 9, revise the texts of §8 before going on |
| **4. Surviving a restart** (built) | Open watches saved in `<state>/relay/watches/` (0600) and resumed at start. One server owns a watch, by pid and start time; others look every minute whether the owner is gone, under a file lock | Unit tests: restart before and after the end, a live and a dead owner. Owner: restart Desktop during a wait, and suspend the computer for 20 minutes |
| **5. Release** | README section, ROADMAP entry, changelog (done; the PoC is removed) | Owner: set up from the README alone on a clean account, then remove everything |

Phase 2 is the smallest useful version. Phase 4 is part of the first release: windows outlive the Desktop app, so
restarting it during long work is normal. The relay needs nothing more for it: a resumed watch goes on with its watch_id
and the next `seq`. Finished watches stay in `<state>/relay/watches/` for a week, so that `get_reply(watch_id=…)` can still
read them.

## 13. Limits that stay

- It depends on a client behavior: Claude "usually" picks up a finished task unprompted [C1]. There is no guarantee.
- In the cloud only some chats have tasks; existing chats may not [C1].
- The Tasks specification used here is its draft version [M1] and may change.
- The end is still read from Claude Code's private transcript and registry formats, as for notifications.
- Cloudflare and Anthropic can see when work ran and how long it took.
- The watch_id is in the chat history. It is worthless without the connector key, and after deletion.

## 14. Decisions

Approved by the owner on 2027-01-01, except Q7, which is built as recommended and can still be changed.

| # | Question | Decision |
|---|---|---|
| Q1 | Check the client first? | Done as far as §12 phase 0 says; the rest is checked with the real relay |
| Q2 | Connector side | **Static key** plus unguessable watch_id |
| Q3 | Signal side | **HMAC** |
| Q4 | Wake the chat when a window needs the user? | **Yes**, after 30 s of waiting, applied by fleetdeck |
| Q5 | Time limit for relay watches | **6 hours**, `FLEETDECK_RELAY_TIMEOUT` |
| Q6 | How soon is a silent computer reported as `lost`? | Heartbeat every **5 minutes**, lost after **15** |
| Q7 | Every watched call when the relay is on, or only on request? | Built: every call; `notify=false` skips it. An extra argument is one more thing for the model to forget |
| Q8 | Is resuming watches after a restart (phase 4) part of the first release? | **Yes** |
| Q9 | Where the Worker code lives | **`relay/` in this repository**, so both sides change together |
| Q10 | Storage | **Durable Objects, one object per deployment** |

## 15. Sources

All read on 2027-01-01.

| | |
|---|---|
| M1 | MCP Tasks extension, draft: <https://github.com/modelcontextprotocol/ext-tasks/blob/main/specification/draft/tasks.md> |
| C1 | Claude Code docs, MCP tasks (requirements, cloud sessions and chats, server authors): <https://code.claude.com/docs/en/mcp> |
| C2 | Custom connectors: <https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp> |
| C3 | Connector authentication: <https://claude.com/docs/connectors/building/authentication> |
| C4 | Adding a custom connector with a key ("Authenticate with request headers"): <https://claude.com/docs/connectors/custom/add-unlisted> |
| S1 | Durable Objects, overview: <https://developers.cloudflare.com/durable-objects/concepts/what-are-durable-objects/> |
| S2 | Durable Objects, pricing and free limits: <https://developers.cloudflare.com/durable-objects/platform/pricing/> |
| S3 | KV, how it works: <https://developers.cloudflare.com/kv/concepts/how-kv-works/> |
| S4 | KV, limits: <https://developers.cloudflare.com/kv/platform/limits/> |
| S5 | D1, limits: <https://developers.cloudflare.com/d1/platform/limits/> |
| S6 | D1, pricing: <https://developers.cloudflare.com/d1/platform/pricing/> |
| S7 | Durable Objects, alarms: <https://developers.cloudflare.com/durable-objects/api/alarms/> |
| S8 | Durable Objects, limits: <https://developers.cloudflare.com/durable-objects/platform/limits/> |
| S9 | Workers, limits: <https://developers.cloudflare.com/workers/platform/limits/> |
