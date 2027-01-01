# fleetdeck completion relay

A small Cloudflare Worker that lets a claude.ai chat continue by itself when work it started through fleetdeck finishes
or stops for the user. fleetdeck sends it signed state changes; the chat waits on it with one tool,
`wait_for_completion`. Design and reasons: [docs/completion-relay.md](../docs/completion-relay.md).

- One deployment per user, in your own Cloudflare account. The free plan is enough for normal use.
- It stores a random watch id, the state, a sequence number and times. Not the instruction, answer, folder or window
  name: a signal with any other field is refused.
- Everything is deleted a day after the work ends.
- No runtime dependencies.

## Keys

| Secret | Who uses it | For |
|---|---|---|
| `CONNECTOR_KEY` | Claude, as `Authorization: Bearer …` | Waiting. Can't report a state |
| `SIGNAL_KEY` | fleetdeck, to sign (HMAC-SHA256). Never sent | Reporting a state. Can't wait or read |

Both are required, at least 32 characters, without spaces, and different. **Without them the Worker answers every request with 503.**

## Test locally

Node 22.13 or newer. In this folder:

```sh
npm test
```

To run it in the local Workers runtime, put two made-up keys in `.dev.vars` (ignored by git), then:

```sh
npx wrangler@4 dev --port 8787
node --env-file=.dev.vars scripts/smoke.js http://127.0.0.1:8787     # in a second terminal
```

## Deploy

1. Make the keys. They go to a file only you can read, outside the repository, and aren't shown. An existing file is
   left alone.

   ```sh
   ( set -C; umask 077; mkdir -p ~/.config/fleetdeck
     printf 'CONNECTOR_KEY=%s\nSIGNAL_KEY=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" \
       > ~/.config/fleetdeck/relay-secrets.env )
   ```

2. Sign in and deploy. The keys are uploaded as Worker secrets together with the code, so the Worker never runs without
   them.

   ```sh
   npx wrangler@4 login
   npx wrangler@4 deploy --secrets-file ~/.config/fleetdeck/relay-secrets.env
   ```

3. Check it, with the URL that the deployment printed:

   ```sh
   node --env-file="$HOME/.config/fleetdeck/relay-secrets.env" scripts/smoke.js <URL>
   ```

   Every line should start with `ok`.

To try a long wait from a chat (after adding the connector), this registers a watch, prints its id for the chat, and
reports `done` after 25 minutes:

```sh
node --env-file="$HOME/.config/fleetdeck/relay-secrets.env" scripts/long-wait.js <URL> 25
```

Later deployments keep the secrets: `npx wrangler@4 deploy`. Keep the key file; fleetdeck reads `SIGNAL_KEY` from it.

## Add the connector

On Free, Pro, Max and Ultra plans (steps from
[Add a connector by URL](https://claude.com/docs/connectors/custom/add-unlisted#authenticate-with-request-headers)):

1. Copy the connector key without showing it (`xclip -selection clipboard` instead of `wl-copy` on X11):

   ```sh
   sed -n 's/^CONNECTOR_KEY=//p' ~/.config/fleetdeck/relay-secrets.env | tr -d '\n' | wl-copy
   ```

2. Open <https://claude.ai/customize/connectors>, then **Add** → **Add custom connector**.
3. Enter the URL with `/mcp` at the end. Don't put a key in it. **Continue**.
4. Choose **API key**, paste the key, and under **Send as** choose **Authorization: Bearer**.
   - If the dialog has **Request headers** instead: header `authorization`, value `Bearer ` followed by the key, **Required**.
   - If Claude has marked another sign-in choice as **Detected**, change it.
5. **Add**. In a **new** chat, turn the connector on under **+** → **Connectors**.

On Team and Enterprise plans an Owner adds it in **Organization settings > Connectors**, and everyone in the organization
then uses the same key. This relay is made for one person; prefer a personal account.

## Turn it on in fleetdeck

Set `FLEETDECK_RELAY_URL` to the deployment's URL in the `env` of the fleetdeck entry in your MCP client's config
(`claude_desktop_config.json` for Claude Desktop), and restart the client. If the key file isn't at
`~/.config/fleetdeck/relay-secrets.env`, also set `FLEETDECK_RELAY_KEY_FILE`. Then ask for a `self_check`: `config.relay.on` should be
`true`. More: [Completion relay](../README.md#completion-relay).

## Changing the connector's key

Claude doesn't show the key again, and it can't be changed in place: to change it, remove the connector and add it again.

## Logs

```sh
npx wrangler@4 tail fleetdeck-relay --format pretty
```

The code logs the method, protocol version and extension names of connector requests, the state of signals, and why a
request was refused. It never logs keys, ids, headers or bodies. Don't use `--format json`: Wrangler then adds each
request's URL and headers.

## Replace the keys

Move `relay-secrets.env` away, repeat step 1 of [Deploy](#deploy), run the `deploy --secrets-file` command again, then
remove the connector and add it with the new key. The old keys stop working with the deployment. fleetdeck reads the new
file by itself.

## Remove everything

1. Take `FLEETDECK_RELAY_URL` out of the client's config and restart the client.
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
