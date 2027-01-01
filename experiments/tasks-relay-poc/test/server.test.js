import assert from "node:assert/strict";
import { afterEach, beforeEach, mock, test } from "node:test";

import worker from "../src/index.js";
import { MODERN_VERSION, TASKS_EXTENSION, handleRequest } from "../src/server.js";

const URL_MCP = "https://poc.example/mcp";
const START = Date.parse("2027-01-01T00:00:00.000Z");
const WITH_TASKS = { extensions: { [TASKS_EXTENSION]: {} } };

let logs;
beforeEach(() => {
  logs = [];
  mock.method(console, "log", (line) => logs.push(line));
});
afterEach(() => mock.restoreAll());

async function send(body, headers = {}, { now = START, method = "POST", url = URL_MCP } = {}) {
  const init = { method, headers: { "Content-Type": "application/json", ...headers } };
  if (method === "POST") init.body = typeof body === "string" ? body : JSON.stringify(body);
  const response = await handleRequest(new Request(url, init), () => now);
  const text = await response.text();
  return { status: response.status, body: text ? JSON.parse(text) : null };
}

function modern(method, params = {}, { capabilities = WITH_TASKS, headers = {}, now } = {}) {
  const name = params.taskId ?? params.name;
  const body = {
    jsonrpc: "2.0",
    id: 1,
    method,
    params: {
      ...params,
      _meta: {
        "io.modelcontextprotocol/protocolVersion": MODERN_VERSION,
        "io.modelcontextprotocol/clientCapabilities": capabilities,
      },
    },
  };
  const all = {
    "MCP-Protocol-Version": MODERN_VERSION,
    "Mcp-Method": method,
    ...(typeof name === "string" && { "Mcp-Name": name }),
    ...headers,
  };
  for (const key of Object.keys(all)) if (all[key] === null) delete all[key];
  return send(body, all, { now });
}

const callWait = (args, options) =>
  modern("tools/call", { name: "wait_demo", ...(args && { arguments: args }) }, options);

test("server/discover advertises the version and the tasks extension", async () => {
  const { status, body } = await modern("server/discover");
  assert.equal(status, 200);
  assert.equal(body.result.resultType, "complete");
  assert.deepEqual(body.result.supportedVersions, [MODERN_VERSION]);
  assert.deepEqual(body.result.capabilities, {
    tools: {},
    extensions: { [TASKS_EXTENSION]: {} },
  });
  assert.equal(body.result.ttlMs, 0);
  assert.equal(body.result.cacheScope, "public");
});

test("tools/list returns only wait_demo", async () => {
  const { body } = await modern("tools/list");
  assert.deepEqual(body.result.tools.map((t) => t.name), ["wait_demo"]);
  const { minimum, maximum, default: fallback } = body.result.tools[0].inputSchema.properties.seconds;
  assert.deepEqual([minimum, maximum, fallback], [5, 600, 180]);
});

test("task is created at once, works, then completes and stays completed", async () => {
  const created = (await callWait()).body.result;
  assert.equal(created.resultType, "task");
  assert.equal(created.status, "working");
  assert.equal(created.createdAt, "2027-01-01T00:00:00.000Z");
  assert.equal(created.pollIntervalMs, 10000);
  assert.ok(created.ttlMs >= 180_000 + 3_600_000);
  assert.match(created.taskId, /^[\x21-\x7e]{1,128}$/);

  const { taskId } = created;
  const working = (await modern("tasks/get", { taskId }, { now: START + 179_999 })).body.result;
  assert.equal(working.resultType, "complete");
  assert.equal(working.status, "working");
  assert.equal(working.taskId, taskId);
  assert.equal(working.result, undefined);

  for (const now of [START + 180_000, START + 3_600_000]) {
    const done = (await modern("tasks/get", { taskId }, { now })).body.result;
    assert.equal(done.resultType, "complete");
    assert.equal(done.status, "completed");
    assert.equal(done.lastUpdatedAt, "2027-01-01T00:03:00.000Z");
    assert.equal(done.result.isError, false);
    assert.equal(
      done.result.content[0].text,
      "180초 대기 완료\n시작: 2027-01-01T00:00:00.000Z\n완료: 2027-01-01T00:03:00.000Z",
    );
  }
});

test("equal calls get different task IDs", async () => {
  const first = (await callWait({ seconds: 5 })).body.result.taskId;
  const second = (await callWait({ seconds: 5 })).body.result.taskId;
  assert.notEqual(first, second);
});

test("seconds outside the limits is a tool error, not a task", async () => {
  for (const seconds of [5, 600]) {
    assert.equal((await callWait({ seconds })).body.result.resultType, "task");
  }
  for (const seconds of [4, 601, 5.5, "60", false]) {
    const { body } = await callWait({ seconds });
    assert.equal(body.result.resultType, "complete");
    assert.equal(body.result.isError, true);
  }
});

test("invalid, future and expired task IDs give -32602", async () => {
  const hex = "0".repeat(32);
  const bad = [
    "nope",
    "",
    `v1.${START}.4.${hex}`,
    `v1.${START}.601.${hex}`,
    `v1.${START}.60.${hex} `,
    `v1.${START}.60.short`,
    `v1.${START + 3_600_000}.60.${hex}`,
    `v1.${START - 48 * 3_600_000}.60.${hex}`,
  ];
  for (const method of ["tasks/get", "tasks/cancel", "tasks/update"]) {
    for (const taskId of bad) {
      // The header is left out because HTTP would trim the trailing space.
      const { body } = await modern(
        method,
        { taskId, inputResponses: {} },
        { headers: { "Mcp-Name": null } },
      );
      assert.equal(body.error?.code, -32602, `${method} ${JSON.stringify(taskId)}`);
    }
    const missing = await modern(method, { inputResponses: {} });
    assert.equal(missing.body.error.code, -32602);
  }
});

test("without the extension: no task, an immediate explanation", async () => {
  for (const capabilities of [{}, { extensions: {} }, { extensions: { "example.com/x": {} } }]) {
    const { status, body } = await callWait({ seconds: 60 }, { capabilities });
    assert.equal(status, 200);
    assert.equal(body.result.resultType, "complete");
    assert.equal(body.result.taskId, undefined);
    assert.match(body.result.content[0].text, /이 클라이언트는 tasks를 선언하지 않음/);
  }
});

test("without the extension: tasks/* gives -32021 with HTTP 400", async () => {
  const { taskId } = (await callWait()).body.result;
  for (const method of ["tasks/get", "tasks/cancel", "tasks/update"]) {
    const { status, body } = await modern(method, { taskId, inputResponses: {} }, { capabilities: {} });
    assert.equal(status, 400);
    assert.equal(body.error.code, -32021);
    assert.deepEqual(body.error.data.requiredCapabilities, WITH_TASKS);
  }
  const listen = { notifications: { taskIds: [taskId] } };
  assert.equal((await modern("subscriptions/listen", listen, { capabilities: {} })).body.error.code, -32021);
});

test("tasks/cancel is acknowledged but the task still completes", async () => {
  const { taskId } = (await callWait({ seconds: 5 })).body.result;
  const ack = await modern("tasks/cancel", { taskId });
  assert.deepEqual(Object.keys(ack.body.result).sort(), ["_meta", "resultType"]);
  assert.equal(ack.body.result.resultType, "complete");
  const later = await modern("tasks/get", { taskId }, { now: START + 5000 });
  assert.equal(later.body.result.status, "completed");
});

test("header and version validation", async () => {
  const missing = await modern("tools/list", {}, { headers: { "Mcp-Method": null } });
  assert.deepEqual([missing.status, missing.body.error.code], [400, -32020]);

  const wrongName = await callWait({}, { headers: { "Mcp-Name": "other" } });
  assert.deepEqual([wrongName.status, wrongName.body.error.code], [400, -32020]);

  const noName = await callWait({}, { headers: { "Mcp-Name": null } });
  assert.deepEqual([noName.status, noName.body.error.code], [400, -32020]);

  const encoded = await callWait({}, { headers: { "Mcp-Name": `=?base64?${btoa("wait_demo")}?=` } });
  assert.equal(encoded.body.result.resultType, "task");

  const version = { "io.modelcontextprotocol/protocolVersion": "1900-01-01" };
  const old = await send(
    { jsonrpc: "2.0", id: 1, method: "server/discover", params: { _meta: version } },
    { "MCP-Protocol-Version": "1900-01-01", "Mcp-Method": "server/discover" },
  );
  assert.deepEqual([old.status, old.body.error.code], [400, -32022]);
  assert.deepEqual(old.body.error.data, { supported: [MODERN_VERSION], requested: "1900-01-01" });

  const noMeta = await send(
    { jsonrpc: "2.0", id: 1, method: "tools/list" },
    { "MCP-Protocol-Version": MODERN_VERSION, "Mcp-Method": "tools/list" },
  );
  assert.deepEqual([noMeta.status, noMeta.body.error.code], [400, -32602]);

  const unknown = await modern("prompts/list");
  assert.deepEqual([unknown.status, unknown.body.error.code], [404, -32601]);
});

test("HTTP surface", async () => {
  assert.equal((await send(null, {}, { method: "GET" })).status, 405);
  assert.equal((await send({}, {}, { url: "https://poc.example/" })).status, 404);
  assert.equal((await modern("tools/list", {}, { headers: { Origin: "https://evil.example" } })).status, 403);
  assert.equal((await modern("tools/list", {}, { headers: { Origin: "https://claude.ai" } })).status, 200);
  assert.equal((await send("{")).body.error.code, -32700);
  assert.equal((await send("[]")).body.error.code, -32600);
  assert.equal((await send({ jsonrpc: "2.0", method: "notifications/initialized" })).status, 202);
});

test("handshake-based client connects and is told it did not declare tasks", async () => {
  const hello = await send({
    jsonrpc: "2.0",
    id: 1,
    method: "initialize",
    params: { protocolVersion: "2025-11-25", capabilities: {}, clientInfo: { name: "x", version: "1" } },
  });
  assert.equal(hello.body.result.protocolVersion, "2025-11-25");
  assert.deepEqual(hello.body.result.capabilities, { tools: {} });

  const headers = { "MCP-Protocol-Version": "2025-11-25" };
  const list = await send({ jsonrpc: "2.0", id: 2, method: "tools/list" }, headers);
  assert.equal(list.body.result.tools.length, 1);
  const call = await send(
    { jsonrpc: "2.0", id: 3, method: "tools/call", params: { name: "wait_demo", arguments: {} } },
    headers,
  );
  assert.match(call.body.result.content[0].text, /선언하지 않음 \(프로토콜 2025-11-25\)/);
});

test("logs hold only method, version and extension names", async () => {
  await callWait({ seconds: 77 }, { headers: { Authorization: "Bearer SECRET" } });
  assert.deepEqual(logs.map(JSON.parse), [
    { method: "tools/call", protocolVersion: MODERN_VERSION, extensions: [TASKS_EXTENSION] },
  ]);

  logs.length = 0;
  await modern("SECRET method", {}, {
    capabilities: { extensions: { "SECRET text": {} } },
    headers: { "MCP-Protocol-Version": "SECRET" },
  });
  assert.deepEqual(logs.map(JSON.parse), [
    { method: "(other)", protocolVersion: "(invalid)", extensions: ["(invalid)"] },
  ]);
});

test("the Worker entry point uses the real clock", async () => {
  const response = await worker.fetch(
    new Request(URL_MCP, {
      method: "POST",
      body: JSON.stringify({ jsonrpc: "2.0", id: "a", method: "ping" }),
    }),
  );
  assert.deepEqual(await response.json(), { jsonrpc: "2.0", id: "a", result: {} });
});
