// Checks a running relay from outside, in real time (about 10 seconds):
//   node --env-file=<file with both keys> scripts/smoke.js <base URL>
// Uses random watch ids, and prints neither the keys nor the URL. What it creates is deleted within about a day.

import assert from "node:assert/strict";

import { sign } from "../src/auth.js";
import { MODERN_VERSION, TASKS_EXTENSION } from "../src/mcp.js";

const base = process.argv[2]?.replace(/\/+$/, "");
const { CONNECTOR_KEY, SIGNAL_KEY } = process.env;
if (!base || !CONNECTOR_KEY || !SIGNAL_KEY) {
  console.error("usage: node --env-file=<file with both keys> scripts/smoke.js <base URL>");
  process.exit(2);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const newId = () => `w_${Buffer.from(crypto.getRandomValues(new Uint8Array(16))).toString("hex")}`;

async function post(path, headers, body) {
  const response = await fetch(base + path, { method: "POST", headers, body });
  return { status: response.status, body: await response.json() };
}

async function signal(watch_id, seq, state, extra = {}, key = SIGNAL_KEY) {
  const body = JSON.stringify({ watch_id, seq, state, ...extra });
  const timestamp = String(Math.floor(Date.now() / 1000));
  const signature = await sign(key, { timestamp, method: "POST", path: "/v1/signal", body });
  return post("/v1/signal", { "X-Fleetdeck-Timestamp": timestamp, "X-Fleetdeck-Signature": signature }, body);
}

function mcp(method, params = {}, { key = CONNECTOR_KEY, tasks = true } = {}) {
  const name = params.taskId ?? params.name;
  const _meta = {
    "io.modelcontextprotocol/protocolVersion": MODERN_VERSION,
    "io.modelcontextprotocol/clientCapabilities": tasks ? { extensions: { [TASKS_EXTENSION]: {} } } : {},
  };
  const headers = {
    "Content-Type": "application/json",
    Accept: "application/json, text/event-stream",
    Authorization: `Bearer ${key}`,
    "MCP-Protocol-Version": MODERN_VERSION,
    "Mcp-Method": method,
    ...(name && { "Mcp-Name": name }),
  };
  return post("/mcp", headers, JSON.stringify({ jsonrpc: "2.0", id: 1, method, params: { ...params, _meta } }));
}

const wait = async (watch_id, after = 0, options) =>
  (await mcp("tools/call", { name: "wait_for_completion", arguments: { watch_id, after } }, options)).body.result;
const getTask = async ({ taskId }) => (await mcp("tasks/get", { taskId })).body.result;
const stateIn = (result) => /^state: (\w+)$/m.exec(result.content[0].text)?.[1];

const checks = {
  "wrong keys are refused": async () => {
    assert.equal((await mcp("tools/list", {}, { key: "x".repeat(64) })).status, 401);
    assert.equal((await signal(newId(), 1, "done", {}, "x".repeat(64))).status, 401);
  },
  "discovery offers tasks": async () => {
    const { result } = (await mcp("server/discover")).body;
    assert.ok(result.capabilities.extensions[TASKS_EXTENSION]);
  },
  "wait, then done": async () => {
    const id = newId();
    await signal(id, 1, "working");
    const task = await wait(id);
    assert.equal(task.resultType, "task");
    assert.equal((await getTask(task)).status, "working");
    assert.equal((await signal(id, 2, "done")).body.waiting, true);
    assert.equal(stateIn((await getTask(task)).result), "done");
  },
  "done, then wait; doubled and late signals": async () => {
    const id = newId();
    await signal(id, 2, "done");
    assert.equal((await signal(id, 2, "done")).body.accepted, false);
    assert.equal((await signal(id, 1, "working")).body.accepted, false);
    assert.equal(stateIn(await wait(id)), "done");
  },
  "stop for the user, then wait again": async () => {
    const id = newId();
    await signal(id, 1, "working");
    const first = await wait(id);
    await signal(id, 2, "needs_user");
    assert.equal(stateIn((await getTask(first)).result), "needs_user");
    const second = await wait(id, 2);
    await signal(id, 3, "working");
    assert.equal((await getTask(second)).status, "working");
    await signal(id, 4, "done");
    assert.equal(stateIn((await getTask(second)).result), "done");
  },
  "no heartbeat, and the time limit": async () => {
    const [silent, limited] = [newId(), newId()];
    await signal(silent, 1, "working", { lease_s: 4 });
    await signal(limited, 1, "working", { max_s: 4 });
    const tasks = [await wait(silent), await wait(limited)];
    for (const task of tasks) assert.equal(task.resultType, "task");
    await sleep(5000);
    assert.equal(stateIn((await getTask(tasks[0])).result), "lost");
    assert.equal(stateIn((await getTask(tasks[1])).result), "timeout");
  },
  "several waits, one cancelled": async () => {
    const id = newId();
    await signal(id, 1, "working");
    const [a, b] = await Promise.all([wait(id), wait(id)]);
    await mcp("tasks/cancel", { taskId: a.taskId });
    await signal(id, 2, "done");
    assert.equal((await getTask(a)).status, "cancelled");
    assert.equal((await getTask(b)).status, "completed");
  },
  "client without tasks": async () => {
    const id = newId();
    await signal(id, 1, "working");
    const result = await wait(id, 0, { tasks: false });
    assert.equal(result.resultType, "complete");
    assert.equal(stateIn(result), "working");
  },
};

const results = await Promise.all(
  Object.entries(checks).map(async ([name, check]) => {
    try {
      await check();
      console.log(`ok    ${name}`);
      return true;
    } catch (error) {
      console.log(`FAIL  ${name}: ${error.code ?? error.name}`); // not the message: it could hold the URL
      return false;
    }
  }),
);
process.exitCode = results.every(Boolean) ? 0 : 1;
