// Two secrets, one per direction. Neither can do the other's job.

const MIN_KEY_CHARS = 32;
export const MAX_CLOCK_DIFFERENCE_S = 5 * 60;

const encoder = new TextEncoder();
const toHex = (buffer) =>
  Array.from(new Uint8Array(buffer), (b) => b.toString(16).padStart(2, "0")).join("");

const usableKey = (value) => typeof value === "string" && value.length >= MIN_KEY_CHARS && !/\s/.test(value);

/** Both keys, or null unless both are set, long enough and different. Null means: refuse everything. */
export function readKeys(env) {
  const { CONNECTOR_KEY: connector, SIGNAL_KEY: signal } = env;
  if (!usableKey(connector) || !usableKey(signal) || connector === signal) return null;
  return { connector, signal };
}

const hmacKey = (secret, usage) =>
  crypto.subtle.importKey("raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, [usage]);

/** `Authorization: Bearer <connector key>`, compared through an HMAC check, whose time doesn't depend on the guess. */
export async function connectorAllowed(headers, connectorKey) {
  const match = /^Bearer (\S+)$/i.exec(headers.get("Authorization") ?? "");
  if (!match) return false;
  const expected = await crypto.subtle.sign("HMAC", await hmacKey(connectorKey, "sign"), encoder.encode(connectorKey));
  return crypto.subtle.verify(
    "HMAC",
    await hmacKey(connectorKey, "verify"),
    expected,
    encoder.encode(match[1]),
  );
}

async function stringToSign(timestamp, method, path, body) {
  const digest = toHex(await crypto.subtle.digest("SHA-256", encoder.encode(body)));
  return encoder.encode(["v1", timestamp, method, path, digest].join("\n"));
}

/** The signature header's value. The relay itself never signs; this is for the tests and the smoke script. */
export async function sign(secret, { timestamp, method, path, body }) {
  const data = await stringToSign(timestamp, method, path, body);
  return `v1=${toHex(await crypto.subtle.sign("HMAC", await hmacKey(secret, "sign"), data))}`;
}

/** "ok", "signature" (missing or wrong) or "stale" (right, but its time is too far from ours). */
export async function checkSignature(headers, secret, { method, path, body, now }) {
  const timestamp = headers.get("X-Fleetdeck-Timestamp") ?? "";
  const match = /^v1=([0-9a-f]{64})$/.exec(headers.get("X-Fleetdeck-Signature") ?? "");
  if (!match || !/^[1-9]\d{0,11}$/.test(timestamp)) return "signature";

  const signature = Uint8Array.from(match[1].match(/../g), (pair) => parseInt(pair, 16));
  const data = await stringToSign(timestamp, method, path, body);
  if (!(await crypto.subtle.verify("HMAC", await hmacKey(secret, "verify"), signature, data))) {
    return "signature";
  }
  return Math.abs(now / 1000 - Number(timestamp)) <= MAX_CLOCK_DIFFERENCE_S ? "ok" : "stale";
}
