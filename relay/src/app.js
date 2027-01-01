// Routing and access checks. Nothing reaches the stored state before the caller has shown a key.

import { checkSignature, connectorAllowed, readKeys } from "./auth.js";
import { WATCH_ID, handleMcp } from "./mcp.js";
import {
  DEFAULT_LEASE_S,
  DEFAULT_WATCH_S,
  MAX_LEASE_S,
  MAX_WATCH_S,
  SIGNAL_STATES,
} from "./watches.js";

const ALLOWED_ORIGINS = ["https://claude.ai", "https://claude.com"];
const MAX_BODY_BYTES = 64 * 1024;
const MAX_HEARTBEAT_WATCHES = 500; // FLEETDECK_NOTIFY_MAX_WATCHES goes up to this

const log = (entry) => console.log(JSON.stringify(entry));

function json(body, status = 200, headers = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store", ...headers },
  });
}

/** The body as text, or null when it is too large. Stops reading at the limit. */
async function readBody(request) {
  if (!request.body) return "";
  const decoder = new TextDecoder();
  let text = "";
  let size = 0;
  for await (const chunk of request.body) {
    size += chunk.byteLength;
    if (size > MAX_BODY_BYTES) return null;
    text += decoder.decode(chunk, { stream: true });
  }
  return text + decoder.decode();
}

const intBetween = (value, min, max) => Number.isSafeInteger(value) && value >= min && value <= max;
const validLease = (value) => intBetween(value, 1, MAX_LEASE_S);

/** The parsed body with defaults, or null. Unknown fields are refused, so nothing else can be sent by mistake. */
function parseSignalBody(text, allowed) {
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    return null;
  }
  if (typeof body !== "object" || body === null || Array.isArray(body)) return null;
  if (Object.keys(body).some((key) => !allowed.includes(key))) return null;
  return { lease_s: DEFAULT_LEASE_S, ...body };
}

const SIGNAL_ROUTES = {
  "/v1/signal": async (text, store) => {
    const parsed = parseSignalBody(text, ["watch_id", "seq", "state", "lease_s", "max_s"]);
    const body = parsed && { max_s: DEFAULT_WATCH_S, ...parsed };
    if (
      !body ||
      !WATCH_ID.test(body.watch_id) ||
      !intBetween(body.seq, 1, Number.MAX_SAFE_INTEGER) ||
      !SIGNAL_STATES.includes(body.state) ||
      !validLease(body.lease_s) ||
      !intBetween(body.max_s, 1, MAX_WATCH_S)
    ) {
      return null;
    }
    const result = await store.signal(body);
    log({ signal: body.state, accepted: result.accepted ?? false });
    if (result.full) return json({ error: "too_many_watches" }, 429);
    const { accepted, seq, state, waiting } = result;
    return json({ accepted, seq, state, waiting });
  },
  "/v1/heartbeat": async (text, store) => {
    const body = parseSignalBody(text, ["watch_ids", "lease_s"]);
    if (
      !body ||
      !Array.isArray(body.watch_ids) ||
      !intBetween(body.watch_ids.length, 1, MAX_HEARTBEAT_WATCHES) ||
      !body.watch_ids.every((id) => WATCH_ID.test(id)) ||
      !validLease(body.lease_s)
    ) {
      return null;
    }
    const result = await store.heartbeat(body);
    log({ heartbeat: result.known.length, unknown: result.unknown.length });
    return json(result);
  },
};

async function handleSignal(request, path, keys, store, now) {
  if (request.method !== "POST") return new Response(null, { status: 405, headers: { Allow: "POST" } });
  const text = await readBody(request);
  if (text === null) return json({ error: "too_large" }, 413);

  const check = await checkSignature(request.headers, keys.signal, { method: "POST", path, body: text, now });
  if (check !== "ok") {
    log({ rejected: check });
    // Only a caller with the right key learns that its clock is off.
    return json({ error: check, ...(check === "stale" && { server_time: Math.floor(now / 1000) }) }, 401);
  }
  return (await SIGNAL_ROUTES[path](text, store)) ?? json({ error: "invalid_body" }, 400);
}

async function handleConnector(request, url, keys, store, now) {
  const origin = request.headers.get("Origin");
  if (origin !== null && origin !== url.origin && !ALLOWED_ORIGINS.includes(origin)) {
    return new Response(null, { status: 403 });
  }
  if (!(await connectorAllowed(request.headers, keys.connector))) {
    log({ rejected: "connector_key" });
    return json({ error: "unauthorized" }, 401, { "WWW-Authenticate": "Bearer" });
  }
  if (request.method !== "POST") return new Response(null, { status: 405, headers: { Allow: "POST" } });
  const text = await readBody(request);
  if (text === null) return json({ error: "too_large" }, 413);
  return handleMcp(request.headers, text, { store, now });
}

/** `openStore()` gives an object with the Watches methods; it is called only after the keys are known to be set. */
export async function handleRequest(request, env, openStore, now = Date.now()) {
  const keys = readKeys(env);
  if (!keys) {
    log({ rejected: "not_configured" });
    return json({ error: "not_configured" }, 503);
  }
  const url = new URL(request.url);
  if (url.pathname === "/mcp") return handleConnector(request, url, keys, openStore(), now);
  if (Object.hasOwn(SIGNAL_ROUTES, url.pathname)) {
    return handleSignal(request, url.pathname, keys, openStore(), now);
  }
  return new Response(null, { status: 404 });
}
