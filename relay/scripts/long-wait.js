// Plays fleetdeck for one long wait, to see whether a chat wakes when it ends:
//   node --env-file=<file with both keys> scripts/long-wait.js <base URL> <minutes>
// Registers a watch, sends a heartbeat every 5 minutes and `done` after the given time. Prints the watch id (made for
// this test only), but neither the keys nor the URL. Keep the computer awake meanwhile.

import { sign } from "../src/auth.js";

const HEARTBEAT_MS = 5 * 60 * 1000;
const RETRY_S = [2, 5, 15, 30, 60];
const MAX_MINUTES = 350; // the relay stops watching after 6 hours

const base = process.argv[2]?.replace(/\/+$/, "");
const minutes = Number(process.argv[3]);
const { SIGNAL_KEY } = process.env;
if (!base || !SIGNAL_KEY || !(minutes > 0 && minutes <= MAX_MINUTES)) {
  console.error("usage: node --env-file=<file with both keys> scripts/long-wait.js <base URL> <minutes, up to 350>");
  process.exit(2);
}

const log = (text, ms = Date.now()) => console.log(`${new Date(ms).toISOString()}  ${text}`);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function sleepUntil(time) {
  // Short steps, so that a suspended computer notices on waking that the time has passed.
  while (Date.now() < time) await sleep(Math.min(time - Date.now(), 5000));
}

/** Sends until accepted or `giveUpAt`. Signed anew each time, since the relay refuses an old signature. */
async function send(path, data, giveUpAt = Infinity) {
  const body = JSON.stringify(data);
  for (let attempt = 0; ; attempt++) {
    const timestamp = String(Math.floor(Date.now() / 1000));
    const signature = await sign(SIGNAL_KEY, { timestamp, method: "POST", path, body });
    const headers = { "X-Fleetdeck-Timestamp": timestamp, "X-Fleetdeck-Signature": signature };
    let problem;
    try {
      const response = await fetch(base + path, { method: "POST", headers, body, signal: AbortSignal.timeout(10_000) });
      if (response.ok) return await response.json();
      problem = `HTTP ${response.status}`;
      if (response.status < 500 && response.status !== 429) {
        log(`${path} refused: ${problem}`);
        process.exit(1);
      }
    } catch (error) {
      problem = error.name; // not the message: it could hold the URL
    }
    const pause = RETRY_S[Math.min(attempt, RETRY_S.length - 1)];
    if (Date.now() + pause * 1000 >= giveUpAt) {
      log(`${path} failed (${problem}), given up`);
      return null;
    }
    log(`${path} failed (${problem}), again in ${pause} s`);
    await sleep(pause * 1000);
  }
}

const watch_id = `w_${Buffer.from(crypto.getRandomValues(new Uint8Array(16))).toString("hex")}`;
const registered = await send("/v1/signal", { watch_id, seq: 1, state: "working" });
const end = Date.now() + minutes * 60 * 1000;
log(`registered  watch_id=${watch_id} waiting=${registered.waiting}`);
log("done is due", end);

// In a short trial, one heartbeat halfway.
const interval = Math.min(HEARTBEAT_MS, (end - Date.now()) / 2);
for (let next = Date.now() + interval; next < end - 1000; next += interval) {
  await sleepUntil(next);
  const reply = await send("/v1/heartbeat", { watch_ids: [watch_id] }, end);
  if (reply) log(`heartbeat   ${reply.known[0] ? `waiting=${reply.known[0].waiting}` : "the relay doesn't know the watch"}`);
}

await sleepUntil(end);
const done = await send("/v1/signal", { watch_id, seq: 2, state: "done" });
// `waiting` here means: a wait was still open when done arrived.
log(`done        accepted=${done.accepted} state=${done.state} waiting=${done.waiting}`);
