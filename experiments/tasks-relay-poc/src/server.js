import {
  DEFAULT_SECONDS,
  MAX_SECONDS,
  MIN_SECONDS,
  createTaskId,
  isValidSeconds,
  parseTaskId,
} from "./task-id.js";

export const MODERN_VERSION = "2026-07-28";
export const TASKS_EXTENSION = "io.modelcontextprotocol/tasks";

const LEGACY_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26"];
const LEGACY_METHODS = ["initialize", "ping", "tools/list", "tools/call"];
const KNOWN_METHODS = new Set([
  ...LEGACY_METHODS,
  "server/discover",
  "tasks/get",
  "tasks/update",
  "tasks/cancel",
  "subscriptions/listen",
  "notifications/initialized",
  "notifications/cancelled",
]);

const META_VERSION = "io.modelcontextprotocol/protocolVersion";
const META_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities";
const META_SERVER_INFO = "io.modelcontextprotocol/serverInfo";

const SERVER_INFO = { name: "tasks-relay-poc", version: "0.1.0" };
const ALLOWED_ORIGINS = ["https://claude.ai", "https://claude.com"];
const MAX_BODY_CHARS = 64 * 1024;

const INVALID_REQUEST = -32600;
const METHOD_NOT_FOUND = -32601;
const INVALID_PARAMS = -32602;
const PARSE_ERROR = -32700;
const HEADER_MISMATCH = -32020;
const MISSING_CAPABILITY = -32021;
const UNSUPPORTED_VERSION = -32022;

const WAIT_DEMO = {
  name: "wait_demo",
  title: "Wait demo",
  description:
    "Runs a timer on the server for the given number of seconds and reports when it started and finished. " +
    "For testing MCP tasks only; it does nothing else.",
  inputSchema: {
    type: "object",
    properties: {
      seconds: {
        type: "integer",
        minimum: MIN_SECONDS,
        maximum: MAX_SECONDS,
        default: DEFAULT_SECONDS,
        description: "How long to wait, in seconds.",
      },
    },
    additionalProperties: false,
  },
  annotations: { readOnlyHint: true, openWorldHint: false },
};

class RpcError extends Error {
  constructor(code, message, { status = 200, data } = {}) {
    super(message);
    this.code = code;
    this.status = status;
    this.data = data;
  }
}

const isObject = (value) =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const iso = (ms) => new Date(ms).toISOString();

const textResult = (text, isError = false) => ({
  content: [{ type: "text", text }],
  isError,
});

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}

function errorResponse(id, error) {
  const { code, message, data, status } = error;
  return json(
    {
      jsonrpc: "2.0",
      ...(id !== undefined && { id }),
      error: { code, message, ...(data !== undefined && { data }) },
    },
    status,
  );
}

// --- Logging: method name, protocol version and extension names, nothing else.
// All three come from the client, so anything not shaped like a name is masked.

function logMessage(message, headerVersion) {
  const params = isObject(message.params) ? message.params : {};
  const meta = isObject(params._meta) ? params._meta : {};
  const legacyHello = message.method === "initialize";
  const version =
    headerVersion ?? meta[META_VERSION] ?? (legacyHello ? params.protocolVersion : undefined);
  const capabilities = legacyHello ? params.capabilities : meta[META_CAPABILITIES];
  const extensions = isObject(capabilities?.extensions) ? Object.keys(capabilities.extensions) : [];

  console.log(
    JSON.stringify({
      method: KNOWN_METHODS.has(message.method) ? message.method : "(other)",
      protocolVersion:
        version === undefined
          ? null
          : /^\d{4}-\d{2}-\d{2}$/.test(version)
            ? version
            : "(invalid)",
      extensions: extensions
        .slice(0, 20)
        .map((name) => (/^[A-Za-z0-9.-]{1,64}\/[A-Za-z0-9._-]{1,64}$/.test(name) ? name : "(invalid)")),
    }),
  );
}

// --- Revision 2026-07-28

function decodeHeaderValue(value) {
  const match = /^=\?base64\?(.*)\?=$/.exec(value);
  if (!match) return value;
  try {
    const bytes = Uint8Array.from(atob(match[1]), (c) => c.charCodeAt(0));
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    return null;
  }
}

function checkHeaders(headers, message, bodyVersion) {
  const mismatch = (name) =>
    new RpcError(HEADER_MISMATCH, `Header mismatch: ${name} is missing or does not match the body`, {
      status: 400,
    });

  if (headers.get("MCP-Protocol-Version") !== bodyVersion) throw mismatch("MCP-Protocol-Version");
  if (headers.get("Mcp-Method") !== message.method) throw mismatch("Mcp-Method");

  const isTaskMethod = message.method.startsWith("tasks/");
  if (message.method !== "tools/call" && !isTaskMethod) return;

  const header = headers.get("Mcp-Name");
  // The core spec requires Mcp-Name on tools/call. For tasks/* only the extension
  // asks clients to send it, for routing we do not need, so absence is tolerated
  // there: otherwise a client that forgets it would look like one that never polls.
  if (header === null && isTaskMethod) return;
  const expected = isTaskMethod ? message.params.taskId : message.params.name;
  if (header === null || decodeHeaderValue(header) !== expected) throw mismatch("Mcp-Name");
}

function requireTasks(declared) {
  if (declared) return;
  throw new RpcError(MISSING_CAPABILITY, "Missing required client capability", {
    status: 400,
    data: { requiredCapabilities: { extensions: { [TASKS_EXTENSION]: {} } } },
  });
}

function requireTask(params, nowMs) {
  const task = parseTaskId(params.taskId, nowMs);
  if (task.error) throw new RpcError(INVALID_PARAMS, task.error);
  return task;
}

function describeTask(taskId, task, nowMs) {
  const { startMs, seconds, dueMs, ttlMs } = task;
  const base = {
    taskId,
    createdAt: iso(startMs),
    ttlMs,
    pollIntervalMs: seconds > 60 ? 10000 : 2000,
  };
  if (nowMs < dueMs) {
    const elapsed = Math.max(0, Math.floor((nowMs - startMs) / 1000));
    return {
      ...base,
      status: "working",
      statusMessage: `${seconds}초 중 ${elapsed}초 경과`,
      lastUpdatedAt: iso(Math.max(startMs, nowMs)),
    };
  }
  return {
    ...base,
    status: "completed",
    lastUpdatedAt: iso(dueMs),
    result: textResult(`${seconds}초 대기 완료\n시작: ${iso(startMs)}\n완료: ${iso(dueMs)}`),
  };
}

function callTool(params, { declared, version, nowMs }) {
  if (params.name !== WAIT_DEMO.name) throw new RpcError(INVALID_PARAMS, "Unknown tool");
  if (params.arguments !== undefined && !isObject(params.arguments)) {
    throw new RpcError(INVALID_PARAMS, "arguments must be an object");
  }
  if (!declared) {
    return textResult(`이 클라이언트는 tasks를 선언하지 않음 (프로토콜 ${version})`);
  }

  const seconds = params.arguments?.seconds ?? DEFAULT_SECONDS;
  if (!isValidSeconds(seconds)) {
    return textResult(`seconds는 ${MIN_SECONDS}~${MAX_SECONDS} 사이의 정수여야 함`, true);
  }
  const taskId = createTaskId(nowMs, seconds);
  return {
    resultType: "task",
    ...describeTask(taskId, parseTaskId(taskId, nowMs), nowMs),
  };
}

function handleModern(message, headers, nowMs) {
  const { method, params } = message;
  const meta = isObject(params._meta) ? params._meta : {};
  const bodyVersion = meta[META_VERSION];
  const requested = bodyVersion ?? headers.get("MCP-Protocol-Version");

  if (typeof requested === "string" && requested !== MODERN_VERSION) {
    // Only the modern version is listed, so that a client able to use it does.
    throw new RpcError(UNSUPPORTED_VERSION, "Unsupported protocol version", {
      status: 400,
      data: { supported: [MODERN_VERSION], requested },
    });
  }
  const capabilities = meta[META_CAPABILITIES];
  if (typeof bodyVersion !== "string" || !isObject(capabilities)) {
    throw new RpcError(INVALID_PARAMS, "Missing required _meta fields", { status: 400 });
  }
  checkHeaders(headers, message, bodyVersion);

  const declared = isObject(capabilities.extensions?.[TASKS_EXTENSION]);

  switch (method) {
    case "server/discover":
      return {
        supportedVersions: [MODERN_VERSION],
        capabilities: { tools: {}, extensions: { [TASKS_EXTENSION]: {} } },
        ttlMs: 0,
        cacheScope: "public",
      };
    case "tools/list":
      return { tools: [WAIT_DEMO], ttlMs: 0, cacheScope: "public" };
    case "tools/call":
      return callTool(params, { declared, version: bodyVersion, nowMs });
    case "tasks/get":
      requireTasks(declared);
      return describeTask(params.taskId, requireTask(params, nowMs), nowMs);
    case "tasks/cancel":
      // Acknowledged only: with no storage there is nowhere to record it.
      requireTasks(declared);
      requireTask(params, nowMs);
      return {};
    case "tasks/update":
      // No task here ever asks for input, so every key is unknown and ignored.
      requireTasks(declared);
      requireTask(params, nowMs);
      if (!isObject(params.inputResponses)) {
        throw new RpcError(INVALID_PARAMS, "inputResponses must be an object");
      }
      return {};
    case "subscriptions/listen":
      if (params.notifications?.taskIds !== undefined) requireTasks(declared);
      break;
  }
  throw new RpcError(METHOD_NOT_FOUND, "Method not found", { status: 404 });
}

// --- Handshake-based revisions. They predate the extension, so they never get a
// task. They are served only so that wait_demo can say so, instead of the
// connector failing to connect for no visible reason.

function isLegacy(message, headers) {
  if (message.method === "initialize") return true;
  const version = headers.get("MCP-Protocol-Version");
  return (
    LEGACY_METHODS.includes(message.method) &&
    message.params._meta?.[META_VERSION] === undefined &&
    (version === null || LEGACY_VERSIONS.includes(version))
  );
}

function handleLegacy({ method, params }, headers, nowMs) {
  switch (method) {
    case "initialize":
      return {
        protocolVersion: LEGACY_VERSIONS.includes(params.protocolVersion)
          ? params.protocolVersion
          : LEGACY_VERSIONS[0],
        capabilities: { tools: {} },
        serverInfo: SERVER_INFO,
      };
    case "ping":
      return {};
    case "tools/list":
      return { tools: [WAIT_DEMO] };
    case "tools/call":
      return callTool(params, {
        declared: false,
        version: headers.get("MCP-Protocol-Version") ?? "2025-03-26",
        nowMs,
      });
  }
}

// --- HTTP

async function readMessage(request) {
  const text = await request.text();
  if (text.length > MAX_BODY_CHARS) {
    throw new RpcError(INVALID_REQUEST, "Request body too large", { status: 413 });
  }
  let message;
  try {
    message = JSON.parse(text);
  } catch {
    throw new RpcError(PARSE_ERROR, "Parse error", { status: 400 });
  }
  if (!isObject(message) || message.jsonrpc !== "2.0" || typeof message.method !== "string") {
    throw new RpcError(INVALID_REQUEST, "Invalid request", { status: 400 });
  }
  return message;
}

export async function handleRequest(request, now = Date.now) {
  const url = new URL(request.url);
  if (url.pathname !== "/mcp") return new Response(null, { status: 404 });

  const origin = request.headers.get("Origin");
  if (origin !== null && origin !== url.origin && !ALLOWED_ORIGINS.includes(origin)) {
    return new Response(null, { status: 403 });
  }
  if (request.method !== "POST") {
    return new Response(null, { status: 405, headers: { Allow: "POST" } });
  }

  let id;
  try {
    const message = await readMessage(request);
    logMessage(message, request.headers.get("MCP-Protocol-Version") ?? undefined);

    if (!("id" in message)) return new Response(null, { status: 202 });
    if (typeof message.id !== "string" && !Number.isInteger(message.id)) {
      throw new RpcError(INVALID_REQUEST, "id must be a string or an integer", { status: 400 });
    }
    id = message.id;

    if (message.params !== undefined && !isObject(message.params)) {
      throw new RpcError(INVALID_PARAMS, "params must be an object", { status: 400 });
    }
    message.params ??= {};

    if (isLegacy(message, request.headers)) {
      return json({ jsonrpc: "2.0", id, result: handleLegacy(message, request.headers, now()) });
    }
    const result = {
      resultType: "complete",
      ...handleModern(message, request.headers, now()),
      _meta: { [META_SERVER_INFO]: SERVER_INFO },
    };
    return json({ jsonrpc: "2.0", id, result });
  } catch (error) {
    if (error instanceof RpcError) return errorResponse(id, error);
    // Not logged: an exception message could quote the request.
    return errorResponse(id, new RpcError(-32603, "Internal error", { status: 500 }));
  }
}
