import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { afterEach, beforeEach, mock, test } from "node:test";

import { handleRequest } from "../src/app.js";
import { sign } from "../src/auth.js";
import { MODERN_VERSION, TASKS_EXTENSION } from "../src/mcp.js";
import { Watches } from "../src/watches.js";

const ENV = { CONNECTOR_KEY: "c".repeat(64), SIGNAL_KEY: "s".repeat(64) };
const WITH_TASKS = { extensions: { [TASKS_EXTENSION]: {} } };
const START = Date.parse("2027-01-01T00:00:00.000Z");
const S = 1000;
const MIN = 60 * S;
const HOUR = 60 * MIN;
const W1 = `w_${"1".repeat(32)}`;
const W2 = `w_${"2".repeat(32)}`;

let now, store, logs, storeOpened;

/** The Durable Object's SQL interface on Node's SQLite, and the fake clock in place of the object's own. */
function fakeStore() {
  const db = new DatabaseSync(":memory:");
  const watches = new Watches({
    exec(query, ...params) {
      const rows = db.prepare(query).all(...params);
      return { toArray: () => rows.map((row) => ({ ...row })) };
    },
  });
  const methods = ["signal", "heartbeat", "wait", "getTask", "cancelTask"];
  const remote = Object.fromEntries(methods.map((name) => [name, async (args) => watches[name](args, now)]));
  return { ...remote, watches };
}

beforeEach(() => {
  now = START;
  store = fakeStore();
  storeOpened = 0;
  logs = [];
  mock.method(console, "log", (line) => logs.push(line));
});
afterEach(() => mock.restoreAll());

async function request(path, { method = "POST", headers = {}, body, env = ENV } = {}) {
  const init = { method, headers };
  if (body !== undefined) init.body = body;
  const open = () => {
    storeOpened++;
    return store;
  };
  const response = await handleRequest(new Request(`https://relay.example${path}`, init), env, open, now);
  const text = await response.text();
  return { status: response.status, headers: response.headers, body: text ? JSON.parse(text) : null };
}

async function signed(path, data, { key = ENV.SIGNAL_KEY, at = now, env, tamper } = {}) {
  const body = JSON.stringify(data);
  const timestamp = String(Math.floor(at / 1000));
  const signature = await sign(key, { timestamp, method: "POST", path, body });
  return request(path, {
    env,
    headers: { "X-Fleetdeck-Timestamp": timestamp, "X-Fleetdeck-Signature": signature },
    body: tamper ? tamper(body) : body,
  });
}

const signal = (watch_id, seq, state, extra = {}) => signed("/v1/signal", { watch_id, seq, state, ...extra });
const heartbeat = (...watch_ids) => signed("/v1/heartbeat", { watch_ids });

function mcp(method, params = {}, { capabilities = WITH_TASKS, key = ENV.CONNECTOR_KEY, env, headers = {} } = {}) {
  const name = params.taskId ?? params.name;
  const meta = {
    "io.modelcontextprotocol/protocolVersion": MODERN_VERSION,
    "io.modelcontextprotocol/clientCapabilities": capabilities,
  };
  return request("/mcp", {
    env,
    headers: {
      "Content-Type": "application/json",
      "MCP-Protocol-Version": MODERN_VERSION,
      "Mcp-Method": method,
      ...(name && { "Mcp-Name": name }),
      ...(key && { Authorization: `Bearer ${key}` }),
      ...headers,
    },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params: { ...params, _meta: meta } }),
  });
}

async function wait(watch_id, after, options) {
  const args = { watch_id, ...(after !== undefined && { after }) };
  return (await mcp("tools/call", { name: "wait_for_completion", arguments: args }, options)).body.result;
}
const getTask = async (taskId) => (await mcp("tasks/get", { taskId })).body.result;
const stateIn = (result) => /^state: (\w+)$/m.exec(result.content[0].text)?.[1];

// --- The normal course

test("a wait becomes a task and completes when the work is done", async () => {
  const registered = await signal(W1, 1, "working");
  assert.deepEqual(registered.body, { accepted: true, seq: 1, state: "working", waiting: false });

  const created = await wait(W1);
  assert.equal(created.resultType, "task");
  assert.equal(created.status, "working");
  assert.match(created.taskId, /^t_[0-9a-f]{32}$/);
  assert.equal(created.pollIntervalMs, 10_000);

  now += 11 * MIN;
  await heartbeat(W1);
  const working = await getTask(created.taskId);
  assert.equal(working.resultType, "complete");
  assert.equal(working.status, "working");
  assert.equal(working.pollIntervalMs, 30_000);

  const done = await signal(W1, 2, "done");
  assert.deepEqual(done.body, { accepted: true, seq: 2, state: "done", waiting: true });
  now += 20 * S;
  const finished = await getTask(created.taskId);
  assert.equal(finished.status, "completed");
  assert.equal(finished.createdAt, "2027-01-01T00:00:00.000Z");
  assert.equal(finished.result.isError, false);
  assert.equal(stateIn(finished.result), "done");
  assert.match(finished.result.content[0].text, /since: 2027-01-01T00:11:00.000Z/);
});

test("work that ended before the wait gives the result at once, without a task", async () => {
  await signal(W1, 1, "working");
  await signal(W1, 2, "done");
  const result = await wait(W1);
  assert.equal(result.resultType, "complete");
  assert.equal(stateIn(result), "done");
});

test("a done that overtakes the registration counts", async () => {
  await signal(W1, 2, "done");
  const late = await signal(W1, 1, "working");
  assert.deepEqual(late.body, { accepted: false, seq: 2, state: "done", waiting: false });
  assert.equal(stateIn(await wait(W1)), "done");
});

test("every final state ends a wait with its own text", async () => {
  const finals = ["done", "failed", "cancelled", "interrupted", "prompt_refused", "window_closed", "timeout"];
  const texts = new Set();
  for (const [i, state] of finals.entries()) {
    const id = `w_${String(i).repeat(32)}`;
    await signal(id, 1, "working");
    const { taskId } = await wait(id);
    await signal(id, 2, state);
    const task = await getTask(taskId);
    assert.equal(task.status, "completed");
    assert.equal(stateIn(task.result), state);
    texts.add(task.result.content[0].text.split("\n\n")[1]);
  }
  assert.equal(texts.size, finals.length);
});

// --- Order

test("doubled and reordered signals are ignored; the first final state wins", async () => {
  await signal(W1, 1, "working");
  await signal(W1, 3, "working");
  assert.equal((await signal(W1, 3, "working")).body.accepted, false);
  assert.equal((await signal(W1, 2, "needs_user")).body.accepted, false);
  assert.equal((await wait(W1)).resultType, "task");

  await signal(W1, 4, "window_closed");
  const after = await signal(W1, 5, "done");
  assert.equal(after.status, 200);
  assert.deepEqual([after.body.accepted, after.body.state], [false, "window_closed"]);
  assert.equal(stateIn(await wait(W1)), "window_closed");
});

// --- Stops for the user

test("a stop ends the wait; waiting again with after wakes for the next thing only", async () => {
  await signal(W1, 1, "working");
  const first = await wait(W1);
  await signal(W1, 2, "needs_user");
  const stopped = await getTask(first.taskId);
  assert.equal(stateIn(stopped.result), "needs_user");
  assert.match(stopped.result.content[0].text, /after=2\b/);

  const second = await wait(W1, 2);
  assert.equal(second.resultType, "task");
  assert.equal((await getTask(second.taskId)).status, "working");
  await signal(W1, 3, "working");
  assert.equal((await getTask(second.taskId)).status, "working");
  await signal(W1, 4, "needs_user");
  assert.match((await getTask(second.taskId)).result.content[0].text, /after=4\b/);

  const third = await wait(W1, 4);
  await signal(W1, 5, "working");
  await signal(W1, 6, "done");
  assert.equal(stateIn((await getTask(third.taskId)).result), "done");
  // The earlier tasks keep what they said.
  assert.equal(stateIn((await getTask(first.taskId)).result), "needs_user");
});

test("a stop that is over doesn't end a wait that starts later", async () => {
  await signal(W1, 1, "working");
  await signal(W1, 2, "needs_user");
  await signal(W1, 3, "working");
  assert.equal((await wait(W1)).resultType, "task");
});

test("a possible startup question is reported as a guess", async () => {
  await signal(W1, 1, "needs_user_startup");
  assert.match((await wait(W1)).content[0].text, /may be stopped on a startup question/);
});

// --- Ends without a signal

test("heartbeats keep a wait alive; without them it ends as lost after 15 minutes", async () => {
  await signal(W1, 1, "working");
  const { taskId } = await wait(W1);
  for (let i = 0; i < 12; i++) {
    now += 5 * MIN;
    assert.deepEqual((await heartbeat(W1)).body.known, [{ watch_id: W1, state: "working", waiting: true }]);
  }
  now += 15 * MIN - 1;
  assert.equal((await getTask(taskId)).status, "working");
  now += 1;
  const lost = await getTask(taskId);
  assert.equal(lost.status, "completed");
  assert.equal(stateIn(lost.result), "lost");

  // The computer comes back: the old task stays as reported, a new wait works.
  await heartbeat(W1);
  assert.equal(stateIn((await getTask(taskId)).result), "lost");
  const again = await wait(W1);
  assert.equal(again.resultType, "task");
  await signal(W1, 2, "done");
  assert.equal(stateIn((await getTask(again.taskId)).result), "done");
  assert.equal(stateIn((await getTask(taskId)).result), "lost");
});

test("the time limit ends a wait even while heartbeats arrive", async () => {
  await signal(W1, 1, "working");
  const { taskId } = await wait(W1);
  while (now < START + 6 * HOUR - 5 * MIN) {
    now += 5 * MIN;
    await heartbeat(W1);
  }
  now = START + 6 * HOUR - 1;
  assert.equal((await getTask(taskId)).status, "working");
  now += 1;
  assert.equal(stateIn((await getTask(taskId)).result), "timeout");
});

test("a shorter limit and lease can be asked for, a too long one not", async () => {
  await signal(W1, 1, "working", { max_s: 60, lease_s: 600 });
  await signal(W2, 1, "working", { max_s: 600, lease_s: 60 });
  now += MIN;
  assert.equal(stateIn(await wait(W1)), "timeout");
  assert.equal(stateIn(await wait(W2)), "lost");
  const other = `w_${"3".repeat(32)}`;
  assert.equal((await signal(other, 1, "working", { max_s: 7 * 24 * 3600 })).status, 400);
  assert.equal((await signal(other, 1, "working", { lease_s: 2 * 3600 })).status, 400);
});

test("everything is deleted a day after the end", async () => {
  await signal(W1, 1, "working");
  const { taskId } = await wait(W1);
  await signal(W1, 2, "done");
  now += 24 * HOUR - 1;
  assert.equal((await getTask(taskId)).status, "completed");
  now += 1;
  assert.equal((await mcp("tasks/get", { taskId })).body.error.code, -32602);
  assert.equal((await wait(W1)).isError, true);
  assert.equal(store.watches.purge(now), null);
  assert.deepEqual(store.watches.sql.exec("SELECT * FROM waits").toArray(), []);
});

// --- Several waits, cancelling

test("several waits at once: each watch ends its own, all waits on one watch end", async () => {
  await signal(W1, 1, "working");
  await signal(W2, 1, "working");
  const a = await wait(W1);
  const b = await wait(W1);
  const c = await wait(W2);
  assert.equal(new Set([a.taskId, b.taskId, c.taskId]).size, 3);

  await signal(W1, 2, "done");
  assert.equal((await getTask(a.taskId)).status, "completed");
  assert.equal((await getTask(b.taskId)).status, "completed");
  assert.equal((await getTask(c.taskId)).status, "working");
  await signal(W2, 2, "failed");
  assert.equal(stateIn((await getTask(c.taskId)).result), "failed");
});

test("the number of waits on one watch is limited", async () => {
  await signal(W1, 1, "working");
  for (let i = 0; i < 20; i++) assert.equal((await wait(W1)).resultType, "task");
  const refused = await wait(W1);
  assert.equal(refused.isError, true);
  assert.equal(refused.resultType, "complete");
});

test("cancelling ends only that wait", async () => {
  await signal(W1, 1, "working");
  const a = await wait(W1);
  const b = await wait(W1);
  const ack = await mcp("tasks/cancel", { taskId: a.taskId });
  assert.deepEqual(Object.keys(ack.body.result).sort(), ["_meta", "resultType"]);

  await signal(W1, 2, "done");
  const cancelled = await getTask(a.taskId);
  assert.equal(cancelled.status, "cancelled");
  assert.equal(cancelled.result, undefined);
  assert.equal((await getTask(b.taskId)).status, "completed");
  // Too late to cancel: a finished task stays finished.
  await mcp("tasks/cancel", { taskId: b.taskId });
  assert.equal((await getTask(b.taskId)).status, "completed");
});

// --- Access

test("signals with a wrong, missing or altered signature are refused and leave nothing behind", async () => {
  const data = { watch_id: W1, seq: 1, state: "done" };
  const wrongKey = await signed("/v1/signal", data, { key: "x".repeat(64) });
  const connectorKey = await signed("/v1/signal", data, { key: ENV.CONNECTOR_KEY });
  const altered = await signed("/v1/signal", data, { tamper: (body) => body.replace("done", "failed") });
  const none = await request("/v1/signal", { body: JSON.stringify(data) });
  const bearer = await request("/v1/signal", {
    headers: { Authorization: `Bearer ${ENV.SIGNAL_KEY}` },
    body: JSON.stringify(data),
  });
  for (const r of [wrongKey, connectorKey, altered, none, bearer]) {
    assert.deepEqual([r.status, r.body], [401, { error: "signature" }]);
  }
  // A signature made for one path doesn't work on another.
  const body = JSON.stringify({ watch_ids: [W1] });
  const timestamp = String(now / 1000);
  const signature = await sign(ENV.SIGNAL_KEY, { timestamp, method: "POST", path: "/v1/signal", body });
  const headers = { "X-Fleetdeck-Timestamp": timestamp, "X-Fleetdeck-Signature": signature };
  assert.equal((await request("/v1/heartbeat", { headers, body })).status, 401);
  assert.equal((await wait(W1)).isError, true);
});

test("a captured signal sent again: no effect within 5 minutes, refused after", async () => {
  await signal(W1, 1, "working");
  const captured = { watch_id: W1, seq: 2, state: "needs_user" };
  const at = now;
  await signed("/v1/signal", captured, { at });
  await signal(W1, 3, "working");

  now += 5 * MIN;
  const early = await signed("/v1/signal", captured, { at });
  assert.deepEqual([early.status, early.body.accepted, early.body.state], [200, false, "working"]);
  now += 1 * S;
  const late = await signed("/v1/signal", captured, { at });
  assert.deepEqual([late.status, late.body], [401, { error: "stale", server_time: now / 1000 }]);
  const future = await signed("/v1/signal", captured, { at: now + 6 * MIN });
  assert.equal(future.body.error, "stale");
});

test("the connector needs its key", async () => {
  await signal(W1, 1, "working");
  for (const key of [null, "x".repeat(64), ENV.SIGNAL_KEY, ENV.CONNECTOR_KEY.slice(1), `${ENV.CONNECTOR_KEY}c`]) {
    for (const method of ["server/discover", "tools/list", "tasks/get"]) {
      const r = await mcp(method, {}, { key });
      assert.equal(r.status, 401);
      assert.equal(r.headers.get("WWW-Authenticate"), "Bearer");
    }
  }
  const inUrl = await request(`/mcp?token=${ENV.CONNECTOR_KEY}`, { body: "{}" });
  assert.equal(inUrl.status, 401);
  const noScheme = await mcp("tools/list", {}, { headers: { Authorization: ENV.CONNECTOR_KEY } });
  assert.equal(noScheme.status, 401);
});

test("without two usable keys every request is refused", async () => {
  const { CONNECTOR_KEY, SIGNAL_KEY } = ENV;
  const broken = [
    {},
    { CONNECTOR_KEY },
    { SIGNAL_KEY },
    { CONNECTOR_KEY: "", SIGNAL_KEY: "" },
    { CONNECTOR_KEY: "short", SIGNAL_KEY },
    { CONNECTOR_KEY, SIGNAL_KEY: CONNECTOR_KEY },
    { CONNECTOR_KEY: ` ${CONNECTOR_KEY}`, SIGNAL_KEY },
  ];
  for (const env of broken) {
    const results = [
      await mcp("tools/list", {}, { env, key: env.CONNECTOR_KEY?.trim() || "undefined" }),
      await signed("/v1/signal", { watch_id: W1, seq: 1, state: "done" }, { env, key: env.SIGNAL_KEY || "undefined" }),
      await request("/", { env, method: "GET" }),
    ];
    for (const r of results) assert.deepEqual([r.status, r.body], [503, { error: "not_configured" }]);
  }
  assert.equal(storeOpened, 0);
});

test("only the agreed fields are accepted", async () => {
  const good = { watch_id: W1, seq: 1, state: "working" };
  const bad = [
    { ...good, window: "my window" },
    { ...good, state: "lost" },
    { ...good, state: "constructor" },
    { ...good, seq: 0 },
    { ...good, seq: "1" },
    { ...good, watch_id: "w_short" },
    { ...good, watch_id: undefined },
    [],
  ];
  for (const data of bad) assert.equal((await signed("/v1/signal", data)).status, 400, JSON.stringify(data));
  for (const watch_ids of [[], ["x"], "w", undefined]) {
    assert.equal((await signed("/v1/heartbeat", { watch_ids })).status, 400);
  }
  assert.deepEqual((await heartbeat(W1)).body, { known: [], unknown: [W1] });
});

// --- Clients without tasks, and the protocol

test("a client that didn't declare tasks gets the state at once, never a task", async () => {
  await signal(W1, 1, "working");
  const options = { capabilities: {} };
  const open = await wait(W1, 0, options);
  assert.equal(open.resultType, "complete");
  assert.equal(stateIn(open), "working");
  assert.match(open.content[0].text, /can't be woken/);
  assert.deepEqual(store.watches.sql.exec("SELECT * FROM waits").toArray(), []);

  const { taskId } = await wait(W1);
  for (const method of ["tasks/get", "tasks/cancel", "tasks/update"]) {
    const r = await mcp(method, { taskId, inputResponses: {} }, options);
    assert.deepEqual([r.status, r.body.error.code], [400, -32021]);
  }
  await signal(W1, 2, "done");
  assert.equal(stateIn(await wait(W1, 0, options)), "done");
});

test("a handshake-based client connects and gets the state", async () => {
  await signal(W1, 1, "working");
  const headers = { Authorization: `Bearer ${ENV.CONNECTOR_KEY}`, "MCP-Protocol-Version": "2025-11-25" };
  const call = async (method, params) =>
    (await request("/mcp", { headers, body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }) })).body.result;
  assert.equal((await call("initialize", { protocolVersion: "2025-11-25" })).protocolVersion, "2025-11-25");
  assert.equal((await call("tools/list")).tools.length, 1);
  const result = await call("tools/call", { name: "wait_for_completion", arguments: { watch_id: W1 } });
  assert.equal(stateIn(result), "working");
});

test("discovery, unknown ids and protocol errors", async () => {
  const discover = (await mcp("server/discover")).body.result;
  assert.deepEqual(discover.supportedVersions, [MODERN_VERSION]);
  assert.deepEqual(discover.capabilities, { tools: {}, ...WITH_TASKS });

  for (const id of [W1, "nope", undefined, 5]) assert.equal((await wait(id)).isError, true);
  await signal(W1, 1, "working");
  for (const after of [-1, 1.5, "2"]) assert.equal((await wait(W1, after)).isError, true);

  for (const method of ["tasks/get", "tasks/cancel", "tasks/update"]) {
    for (const taskId of ["nope", `t_${"0".repeat(32)}`]) {
      const r = await mcp(method, { taskId, inputResponses: {} });
      assert.equal(r.body.error.code, -32602);
    }
  }
  const wrongName = await mcp("tools/call", { name: "wait_for_completion" }, { headers: { "Mcp-Name": "x" } });
  assert.deepEqual([wrongName.status, wrongName.body.error.code], [400, -32020]);
  const wrongVersion = await mcp("tools/list", {}, { headers: { "MCP-Protocol-Version": "2025-11-25" } });
  assert.deepEqual([wrongVersion.status, wrongVersion.body.error.code], [400, -32020]);
  assert.deepEqual([(await mcp("prompts/list")).status], [404]);
  assert.equal((await mcp("tools/list", {}, { headers: { Origin: "https://evil.example" } })).status, 403);

  const auth = { Authorization: `Bearer ${ENV.CONNECTOR_KEY}` };
  assert.equal((await request("/mcp", { method: "GET", headers: auth })).status, 405);
  assert.equal((await request("/mcp", { headers: auth, body: "x".repeat(70_000) })).status, 413);
  assert.equal((await request("/other", { headers: auth, body: "{}" })).status, 404);
});

test("logs hold no keys, ids or message text", async () => {
  await signal(W1, 1, "working");
  await heartbeat(W1);
  const { taskId } = await wait(W1);
  await getTask(taskId);
  await mcp("SECRET method");
  await mcp("tools/list", {}, { key: "SECRET-key" });
  await signed("/v1/signal", { watch_id: W1, seq: 2, state: "done" }, { key: "SECRET-key" });
  const all = logs.join("\n");
  assert.ok(logs.length >= 7);
  for (const secret of [ENV.CONNECTOR_KEY, ENV.SIGNAL_KEY, W1, taskId, "SECRET", "relay.example"]) {
    assert.ok(!all.includes(secret), `log contains ${secret}`);
  }
});
