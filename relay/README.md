# fleetdeck completion relay

[한국어 안내](README.ko.md)

A small Cloudflare Worker that lets a claude.ai chat continue by itself when work it started through fleetdeck finishes
or stops for the user. fleetdeck sends it signed state changes; the chat waits on it with one tool,
`wait_for_completion`. Design and reasons: [docs/completion-relay.md](../docs/completion-relay.md).

- One deployment per user, in your own Cloudflare account. The free plan is enough for normal use.
- It stores a random watch ID (`watch_id`), the state, a sequence number and times. Not the instruction, answer, folder or window
  name: a signal with any other field is refused.
- Everything is deleted a day after the work ends.
- No runtime dependencies.

> **Version.** fleetdeck 0.1.3, the newest release on PyPI, can't use the relay yet. The next release will. Until then, run
> fleetdeck from source, as in [step 5](#5-turn-it-on-in-fleetdeck).

## Setup

Three things have to know each other: the **relay** (steps 1–3), a **connector** in claude.ai through which the chat waits
(step 4), and **fleetdeck** on your computer, which reports when work ends (step 5). Allow about 20 minutes.

### Before you start

| You need | Notes |
|---|---|
| fleetdeck working in Claude Desktop | [Quick start](../README.md#quick-start) |
| A Cloudflare account | <https://dash.cloudflare.com/sign-up>; the free plan will do |
| Node.js 22.13 or newer, with `npx` | <https://nodejs.org/en/download>; check with `node --version` |
| `git`, `openssl` and `python3` | Most Linux systems have them |
| A clipboard tool | To paste a key without showing it: `wl-clipboard` on Wayland, `xclip` on X11 |

`echo $XDG_SESSION_TYPE` prints `wayland` or `x11`. On Ubuntu and Debian, install the tool for Wayland with

```sh
sudo apt install wl-clipboard
```

or the one for X11 with

```sh
sudo apt install xclip
```

Get the code. Every later command that starts with `npx` or `node` is run in this `relay` folder.

```sh
git clone https://github.com/ngenieer/fleetdeck-mcp
cd fleetdeck-mcp/relay
```

### 1. Make the keys

They go to a file only you can read, outside the repository, and aren't shown. An existing file is left alone
(`cannot overwrite existing file`).

```sh
( set -C; umask 077; mkdir -p ~/.config/fleetdeck
  printf 'CONNECTOR_KEY=%s\nSIGNAL_KEY=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" \
    > ~/.config/fleetdeck/relay-secrets.env )
```

### 2. Deploy

The keys are uploaded as Worker secrets together with the code, so the Worker never runs without them.

```sh
npx wrangler@4 login
npx wrangler@4 deploy --secrets-file ~/.config/fleetdeck/relay-secrets.env
```

On a new Cloudflare account, the first deployment asks whether to register a `workers.dev` subdomain. Say yes and choose a
name; if you decline, the deployment fails.

The deployment prints the relay's address, `https://fleetdeck-relay.<your-subdomain>.workers.dev`. Below it is called
`<relay-address>`. Later deployments keep the secrets: `npx wrangler@4 deploy`. Keep the key file; fleetdeck reads
`SIGNAL_KEY` from it.

### 3. Check the relay

```sh
node --env-file="$HOME/.config/fleetdeck/relay-secrets.env" scripts/smoke.js <relay-address>
```

Every line should start with `ok`. If one starts with `FAIL`:

- Check the address: the one from step 2, here **without** `/mcp`.
- Check that the key file is the one you deployed. If you made it again since, or aren't sure, repeat the
  `deploy --secrets-file` command of step 2.
- Right after a first deployment the address may not answer yet. Wait a minute and try again.

### 4. Add the connector

The same address is written in two ways. Mixing them up is the most common mistake:

| Where | Address |
|---|---|
| The connector in claude.ai (this step) | `<relay-address>/mcp`, **with** `/mcp` at the end |
| `FLEETDECK_RELAY_URL` for fleetdeck (step 5) | `<relay-address>`, **without** `/mcp` |

Two limits of the Free plan:

- It allows **one** custom connector. If you already have one, remove it first.
- Waiting uses MCP tasks, and on the Free plan only some accounts have them in chats; no setting turns them on. New chats on
  Pro, Max, Ultra, Team and Enterprise plans have them, except incognito chats on Team and Enterprise and organizations with
  HIPAA or zero data retention
  ([MCP tasks in cloud sessions and claude.ai chats](https://code.claude.com/docs/en/mcp#mcp-tasks-in-the-cloud)).

On Free, Pro, Max and Ultra plans (steps from
[Add a connector by URL](https://claude.com/docs/connectors/custom/add-unlisted#authenticate-with-request-headers)):

1. Copy the connector key without showing it. On Wayland:

   ```sh
   sed -n 's/^CONNECTOR_KEY=//p' ~/.config/fleetdeck/relay-secrets.env | tr -d '\n' | wl-copy
   ```

   On X11:

   ```sh
   sed -n 's/^CONNECTOR_KEY=//p' ~/.config/fleetdeck/relay-secrets.env | tr -d '\n' | xclip -selection clipboard
   ```

2. Open <https://claude.ai/customize/connectors>, then **Add** → **Add custom connector**.
3. Enter the address with `/mcp` at the end. Don't put a key in it. **Continue**.
4. Choose **API key**, paste the key, and under **Send as** choose **Authorization: Bearer**.
   - If there is no **API key**, choose **No sign-in** and use **Request headers**, which may be under **Advanced**: header
     `authorization`, value `Bearer ` followed by the key, **Required**.
   - If Claude has marked another sign-in choice as **Detected**, change it.
5. **Add**. Then copy something else, so that the key doesn't stay in the clipboard.

On Team and Enterprise plans an Owner adds it in **Organization settings > Connectors**, and everyone in the organization
then uses the same key. This relay is made for one person; prefer a personal account.

### 5. Turn it on in fleetdeck

1. Fetch fleetdeck from source once, so that Claude Desktop doesn't have to wait for it (not needed once a release later
   than 0.1.3 is out):

   ```sh
   uvx --from git+https://github.com/ngenieer/fleetdeck-mcp fleetdeck-mcp --version
   ```

   This may still print `0.1.3`, because the number only changes with a release.

2. **Quit Claude Desktop completely**, from its menu or tray icon. Closing the window can leave it running with the old
   settings.
3. Edit `~/.config/Claude/claude_desktop_config.json`. This is a complete file; if yours has other entries, keep them and
   change only `fleetdeck`:

   ```json
   {
     "mcpServers": {
       "fleetdeck": {
         "command": "<path-to-uvx>",
         "args": ["--from", "git+https://github.com/ngenieer/fleetdeck-mcp", "fleetdeck-mcp"],
         "env": {
           "FLEETDECK_CWD": "<your-projects-folder>",
           "FLEETDECK_RELAY_URL": "<relay-address>"
         }
       }
     }
   }
   ```

   `<path-to-uvx>` is what `which uvx` prints, and `<your-projects-folder>` a full path. With a release later than 0.1.3,
   `"args": ["fleetdeck-mcp"]` is enough. If the key file isn't at `~/.config/fleetdeck/relay-secrets.env`, also set
   `FLEETDECK_RELAY_KEY_FILE`.

4. Check what you wrote. This prints names and verdicts, never a value:

   ```sh
   python3 - <<'EOF'
   import json, pathlib, re
   path = pathlib.Path.home() / ".config/Claude/claude_desktop_config.json"
   server = json.loads(path.read_text())["mcpServers"]["fleetdeck"]
   env = server.get("env", {})
   for name, value in env.items():
       print(name, "is set" if value.strip() else "is EMPTY")
   url = env.get("FLEETDECK_RELAY_URL", "")
   print("command:", "is a full path" if server.get("command", "").startswith("/") else "NOT A FULL PATH")
   print("relay address:", "looks right" if re.fullmatch(r"https://[^/\s<>]+/?", url) else "MISSING OR WRONG")
   EOF
   ```

   And the key file, which should give `600` and `2` (both keys are there):

   ```sh
   stat -c '%a' ~/.config/fleetdeck/relay-secrets.env
   grep -cE '^(CONNECTOR|SIGNAL)_KEY=.{32,}$' ~/.config/fleetdeck/relay-secrets.env
   ```

5. Start Claude Desktop again.

### 6. First test

1. In Claude Desktop, open a **new** chat and turn the connector on under **+** → **Connectors**.
2. Ask for a check:

   ```text
   Run fleetdeck's self_check. Tell me config.relay and config_warning.
   ```

   `config.relay.on` should be `true`, and there should be no `config_warning`.

3. Start work that takes more than a minute (a shorter answer comes back at once, without the relay). Put in one of your
   project folders:

   ```text
   With fleetdeck, open a Claude Code window in <project-folder> and have it read the code and write a detailed
   overview of every part, without changing anything. Wait for it with the completion relay and then summarize the answer.
   ```

4. The chat should call `wait_for_completion` and end its turn. Don't write anything.
5. When the window has finished, the chat should go on by itself, call `get_reply` and give you the summary.

Then ask for `self_check` again: `config.relay.last_send.outcome` should be `ok`. How soon the chat wakes varies: about 4
seconds after the end in one test, about 12 minutes in another.

## Troubleshooting

Ask for fleetdeck's `self_check` first. It shows neither the address nor a key.

| What you see | Why | What to do |
|---|---|---|
| **503** from the relay, or `last_send.outcome: "http 503"` | The Worker has no usable keys | Repeat step 2 with `--secrets-file` |
| **401** when adding the connector or in the chat | The connector sends no key or a wrong one | Remove the connector and repeat step 4; **Send as** must be **Authorization: Bearer** |
| `last_send.outcome: "http 401"` | `SIGNAL_KEY` in the key file isn't the deployed one, or the computer's clock is more than 5 minutes off (then `clock_offset_s` is shown) | Repeat step 2, or set the clock. fleetdeck tries again within 5 minutes |
| `last_send.outcome: "http 404"` | `FLEETDECK_RELAY_URL` is another Worker's address | Use the address from step 2 |
| `config.relay.on` is `false` | `why_off` or `problem` next to it says why: address not set, not `https://`, key file not found or readable by others | Fix that, then quit and restart the app. For the key file's mode: `chmod 600` |
| `config_warning` names a variable, for example `FLEEDECK_RELAY_URL` | The name is misspelled, so it is ignored | Use the name after "did you mean" |
| `self_check` has no `config.relay` | fleetdeck 0.1.3 or older is running, or the app wasn't quit completely | Step 5, from the top |
| fleetdeck's tools are missing in the chat | The server didn't start: mostly `command` isn't a full path, or the JSON is broken | Run the check in step 5.4 and look at `~/.config/Claude/logs/mcp-server-fleetdeck.log` |
| `wait_for_completion` is missing in the chat | The connector is off in this chat | **+** → **Connectors**; if it doesn't help, open a new chat |
| The chat doesn't wait, or asks you to check | The model decides whether to wait | Tell it to wait with the completion relay |
| `wait_for_completion` fails or returns at once, though the work goes on | This chat has no MCP tasks (see the plans in step 4) | Try a new chat, not an incognito one. On the Free plan your account may not have them |
| The chat wakes late | A chat that has been quiet for a while may look only when you write again; the cause isn't known | Write anything, for example "is it done?". For long work, have the chat also schedule a check for itself |
| The chat wakes but the work isn't finished (`needs_user`) | The window has been waiting for your approval for 30 seconds | Answer in that window; then tell the chat to go on waiting |

To try a long wait without any real work, this registers a watch, prints its `watch_id` for the chat, and reports `done` after 25
minutes:

```sh
node --env-file="$HOME/.config/fleetdeck/relay-secrets.env" scripts/long-wait.js <relay-address> 25
```

The Worker's log:

```sh
npx wrangler@4 tail fleetdeck-relay --format pretty
```

The code logs the method, protocol version and extension names of connector requests, the state of signals, and why a
request was refused. It never logs keys, ids, headers or bodies. Don't use `--format json`: Wrangler then adds each
request's URL and headers.

## Keys

| Secret | Who uses it | For |
|---|---|---|
| `CONNECTOR_KEY` | Claude, as `Authorization: Bearer …` | Waiting. Can't report a state |
| `SIGNAL_KEY` | fleetdeck, to sign (HMAC-SHA256). Never sent | Reporting a state. Can't wait or read |

Both are required, at least 32 characters, without spaces, and different. **Without them the Worker answers every request with 503.**

Claude doesn't show the connector's key again, and it can't be changed in place: to change it, remove the connector and add
it again.

**To replace both keys**, move `relay-secrets.env` away, repeat steps 1 and 2, then remove the connector and add it with the
new key. The old keys stop working with the deployment. fleetdeck reads the new file by itself.

## Remove everything

1. Quit Claude Desktop, take `FLEETDECK_RELAY_URL` out of its config, and start it again.
2. <https://claude.ai/customize/connectors/yours>: select the connector, three-dot menu, **Remove**.
3. In this folder, delete the Worker with its stored data:

   ```sh
   npx wrangler@4 delete --name fleetdeck-relay
   ```

4. Delete the key file, and sign out if you don't use Cloudflare otherwise:

   ```sh
   rm ~/.config/fleetdeck/relay-secrets.env
   npx wrangler@4 logout
   ```

Remove the connector before the Worker. If the Worker goes first, a chat that is still waiting gets failed status checks and is told
that tracking stopped.

## Development

```sh
npm test
```

To run it in the local Workers runtime, put two made-up keys in `.dev.vars` (ignored by git), then start it, and check it
from a second terminal:

```sh
npx wrangler@4 dev --port 8787
```

```sh
node --env-file=.dev.vars scripts/smoke.js http://127.0.0.1:8787
```
