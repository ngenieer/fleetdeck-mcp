// The chat's side: MCP 2026-07-28 over HTTP with the Tasks extension, and one tool. Grown from
// experiments/tasks-relay-poc/src/server.js.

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
const SERVER_INFO = { name: "fleetdeck-relay", version: "0.1.0" };

const INVALID_REQUEST = -32600;
const METHOD_NOT_FOUND = -32601;
const INVALID_PARAMS = -32602;
const INTERNAL_ERROR = -32603;
const PARSE_ERROR = -32700;
const HEADER_MISMATCH = -32020;
const MISSING_CAPABILITY = -32021;
const UNSUPPORTED_VERSION = -32022;

const FAST_POLL_MS = 10_000;
const SLOW_POLL_MS = 30_000;
const SLOW_AFTER_MS = 10 * 60 * 1000;

export const WATCH_ID = /^w_[0-9a-f]{32}$/;
const TASK_ID = /^t_[0-9a-f]{32}$/;

const INSTRUCTIONS =
  "Tells this chat when work started through fleetdeck on the user's computer finishes or stops for the user. " +
  "When a fleetdeck result has a relay key with a watch_id, call wait_for_completion with it and end your turn. " +
  "What comes back is a signal, not the answer: read the answer with fleetdeck's own tools.";

const WAIT_TOOL = {
  name: "wait_for_completion",
  title: "Wait for completion",
  description:
    "Waits until work started through fleetdeck finishes or stops for the user. Call it right after a fleetdeck " +
    "result that has a relay key, then tell the user you will report back and end your turn. The result says only " +
    "what state the work is in; read the answer itself with the call named in the fleetdeck result's read_with.",
  inputSchema: {
    type: "object",
    properties: {
      watch_id: { type: "string", description: "relay.watch_id from the fleetdeck result, as it is." },
      after: {
        type: "integer",
        minimum: 0,
        default: 0,
        description: "When waiting again after a stop: the seq from the previous result. Otherwise leave it out.",
      },
    },
    required: ["watch_id"],
    additionalProperties: false,
  },
  annotations: { readOnlyHint: true, openWorldHint: false },
};

// Fixed sentences only. fleetdeck can't send text, so a stolen signal key can't put words in front of the model.
const READ = "Read the answer with the read_with call from the fleetdeck result";
const USER_STOP =
  "Tell the user to approve, deny or answer in that window; never do it for them. " +
  "Then call wait_for_completion again with the same watch_id and after=";
const OUTCOME_TEXT = {
  done: () => `The work finished. ${READ} and report it.`,
  failed: () => `The work failed. ${READ}, report it, and don't start it again on your own.`,
  cancelled: () => "The work was cancelled. Tell the user.",
  interrupted: () =>
    `The user interrupted the work, or typed a new instruction in that window. ${READ} if it helps, and don't resend.`,
  prompt_refused: () =>
    "The user refused a permission prompt in that window, so the work ended there. Don't retry it; ask the user what to do next.",
  window_closed: () => `The window closed before the work finished. ${READ}, report what there is, and don't resend.`,
  timeout: () =>
    `The time limit for watching passed; the work may still be running but is no longer watched. ${READ} once and tell the user.`,
  lost: () =>
    "No signal from the user's computer for a while. It may be off, asleep or offline, and the work may be running or " +
    `finished. ${READ}. If that isn't possible, tell the user and stop. Only if it shows the work still running, call ` +
    "wait_for_completion again with the same watch_id.",
  needs_user: (seq) => `The work has stopped and needs the user. ${USER_STOP}${seq}.`,
  needs_user_startup: (seq) =>
    `The window hasn't started working; it may be stopped on a startup question only the user can answer. ${USER_STOP}${seq}.`,
};

class RpcError extends Error {
  constructor(code, message, { status = 200, data } = {}) {
    super(message);
    this.code = code;
    this.status = status;
    this.data = data;
  }
}

const isObject = (value) => typeof value === "object" && value !== null && !Array.isArray(value);
const iso = (ms) => new Date(ms).toISOString();
const textResult = (text, isError = false) => ({ content: [{ type: "text", text }], isError });
const outcomeResult = ({ state, seq, at }) =>
  textResult(`state: ${state}\nsince: ${iso(at)}\nseq: ${seq}\n\n${OUTCOME_TEXT[state](seq)}`);

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}

function errorResponse(id, { code, message, data, status }) {
  const error = { code, message, ...(data !== undefined && { data }) };
  return json({ jsonrpc: "2.0", ...(id !== undefined && { id }), error }, status);
}

// Method, protocol version and extension names, nothing else. They come from the client, so anything not shaped
// like a name is masked.
function logMessage(message, headerVersion) {
  const params = isObject(message.params) ? message.params : {};
  const meta = isObject(params._meta) ? params._meta : {};
  const legacyHello = message.method === "initialize";
  const version = headerVersion ?? meta[META_VERSION] ?? (legacyHello ? params.protocolVersion : undefined);
  const capabilities = legacyHello ? params.capabilities : meta[META_CAPABILITIES];
  const extensions = isObject(capabilities?.extensions) ? Object.keys(capabilities.extensions) : [];
  console.log(
    JSON.stringify({
      method: KNOWN_METHODS.has(message.method) ? message.method : "(other)",
      protocolVersion:
        version === undefined ? null : /^\d{4}-\d{2}-\d{2}$/.test(version) ? version : "(invalid)",
      extensions: extensions
        .slice(0, 20)
        .map((name) => (/^[A-Za-z0-9.-]{1,64}\/[A-Za-z0-9._-]{1,64}$/.test(name) ? name : "(invalid)")),
    }),
  );
}

// --- The tool and its tasks

function taskResult(task, now) {
  const base = {
    taskId: task.task_id,
    status: task.status,
    createdAt: iso(task.created_at),
    lastUpdatedAt: iso(task.updated_at),
    ttlMs: task.delete_at - task.created_at,
    pollIntervalMs: now - task.created_at < SLOW_AFTER_MS ? FAST_POLL_MS : SLOW_POLL_MS,
  };
  if (task.status === "completed") return { ...base, result: outcomeResult(task.outcome) };
  if (task.status === "cancelled") {
    return { ...base, statusMessage: "Stopped waiting. The work on the computer was not stopped." };
  }
  return { ...base, statusMessage: "Waiting for a signal from the computer." };
}

async function callTool(params, { declared, store, now }) {
  if (params.name !== WAIT_TOOL.name) throw new RpcError(INVALID_PARAMS, "Unknown tool");
  if (params.arguments !== undefined && !isObject(params.arguments)) {
    throw new RpcError(INVALID_PARAMS, "arguments must be an object");
  }
  const { watch_id, after = 0 } = params.arguments ?? {};
  if (!Number.isSafeInteger(after) || after < 0) return textResult("after must be an integer, 0 or more.", true);

  const wait = WATCH_ID.test(watch_id) ? await store.wait({ watch_id, after, declared }) : { unknown: true };
  if (wait.unknown) {
    return textResult(
      "No such watch_id: it is mistyped, or older than a day. Use the relay.watch_id of the fleetdeck result as it is, " +
        "or check with fleetdeck's own tools.",
      true,
    );
  }
  if (wait.full) return textResult("Too many waits on this watch_id. Check with fleetdeck's own tools.", true);
  if (wait.outcome) return outcomeResult(wait.outcome);
  if (wait.open) {
    return textResult(
      "state: working\n\nNot finished, and this chat can't be woken: the client didn't declare MCP tasks. " +
        "Tell the user, and check later with the read_with call from the fleetdeck result.",
    );
  }
  return { resultType: "task", ...taskResult(wait.task, now) };
}

function requireTasks(declared) {
  if (declared) return;
  throw new RpcError(MISSING_CAPABILITY, "Missing required client capability", {
    status: 400,
    data: { requiredCapabilities: { extensions: { [TASKS_EXTENSION]: {} } } },
  });
}

async function taskMethod(method, params, { store, now }) {
  const { taskId } = params;
  const known = typeof taskId === "string" && TASK_ID.test(taskId);
  const found = known && (method === "tasks/cancel" ? await store.cancelTask(taskId) : await store.getTask(taskId));
  if (!found) throw new RpcError(INVALID_PARAMS, "Task not found");
  if (method === "tasks/get") return taskResult(found, now);
  if (method === "tasks/update" && !isObject(params.inputResponses)) {
    throw new RpcError(INVALID_PARAMS, "inputResponses must be an object");
  }
  return {}; // tasks/update: no task here asks for input, so every key is unknown and ignored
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
    new RpcError(HEADER_MISMATCH, `Header mismatch: ${name} is missing or does not match the body`, { status: 400 });

  if (headers.get("MCP-Protocol-Version") !== bodyVersion) throw mismatch("MCP-Protocol-Version");
  if (headers.get("Mcp-Method") !== message.method) throw mismatch("Mcp-Method");

  const isTaskMethod = message.method.startsWith("tasks/");
  if (message.method !== "tools/call" && !isTaskMethod) return;
  const header = headers.get("Mcp-Name");
  // Only the extension asks for it on tasks/*, for routing that isn't needed here, so its absence is tolerated.
  if (header === null && isTaskMethod) return;
  const expected = isTaskMethod ? message.params.taskId : message.params.name;
  if (header === null || decodeHeaderValue(header) !== expected) throw mismatch("Mcp-Name");
}

async function handleModern(message, headers, context) {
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
        instructions: INSTRUCTIONS,
        ttlMs: 0,
        cacheScope: "private",
      };
    case "tools/list":
      return { tools: [WAIT_TOOL], ttlMs: 0, cacheScope: "private" };
    case "tools/call":
      return callTool(params, { ...context, declared });
    case "tasks/get":
    case "tasks/cancel":
    case "tasks/update":
      requireTasks(declared);
      return taskMethod(method, params, context);
    case "subscriptions/listen":
      if (params.notifications?.taskIds !== undefined) requireTasks(declared);
      break;
  }
  throw new RpcError(METHOD_NOT_FOUND, "Method not found", { status: 404 });
}

// --- Handshake-based revisions. They predate the extension, so they never get a task; the tool still tells the
// current state, and that the chat can't be woken.

function isLegacy(message, headers) {
  if (message.method === "initialize") return true;
  const version = headers.get("MCP-Protocol-Version");
  return (
    LEGACY_METHODS.includes(message.method) &&
    message.params._meta?.[META_VERSION] === undefined &&
    (version === null || LEGACY_VERSIONS.includes(version))
  );
}

async function handleLegacy({ method, params }, context) {
  switch (method) {
    case "initialize":
      return {
        protocolVersion: LEGACY_VERSIONS.includes(params.protocolVersion)
          ? params.protocolVersion
          : LEGACY_VERSIONS[0],
        capabilities: { tools: {} },
        serverInfo: SERVER_INFO,
        instructions: INSTRUCTIONS,
      };
    case "ping":
      return {};
    case "tools/list":
      return { tools: [WAIT_TOOL] };
    case "tools/call":
      return callTool(params, { ...context, declared: false });
  }
}

/** Answers one authenticated POST. `store` has the Watches methods, `now` is the time in ms. */
export async function handleMcp(headers, body, { store, now }) {
  let id;
  try {
    let message;
    try {
      message = JSON.parse(body);
    } catch {
      throw new RpcError(PARSE_ERROR, "Parse error", { status: 400 });
    }
    if (!isObject(message) || message.jsonrpc !== "2.0" || typeof message.method !== "string") {
      throw new RpcError(INVALID_REQUEST, "Invalid request", { status: 400 });
    }
    logMessage(message, headers.get("MCP-Protocol-Version") ?? undefined);

    if (!("id" in message)) return new Response(null, { status: 202 });
    if (typeof message.id !== "string" && !Number.isInteger(message.id)) {
      throw new RpcError(INVALID_REQUEST, "id must be a string or an integer", { status: 400 });
    }
    id = message.id;
    if (message.params !== undefined && !isObject(message.params)) {
      throw new RpcError(INVALID_PARAMS, "params must be an object", { status: 400 });
    }
    message.params ??= {};

    if (isLegacy(message, headers)) {
      return json({ jsonrpc: "2.0", id, result: await handleLegacy(message, { store, now }) });
    }
    const result = {
      resultType: "complete",
      ...(await handleModern(message, headers, { store, now })),
      _meta: { [META_SERVER_INFO]: SERVER_INFO },
    };
    return json({ jsonrpc: "2.0", id, result });
  } catch (error) {
    if (error instanceof RpcError) return errorResponse(id, error);
    console.log(JSON.stringify({ error: "mcp" })); // not the message: it could quote the request
    return errorResponse(id, new RpcError(INTERNAL_ERROR, "Internal error", { status: 500 }));
  }
}
