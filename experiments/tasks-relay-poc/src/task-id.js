// The task ID is the whole task record: v1.<start ms>.<seconds>.<128 random bits>.
// Nothing is stored, and nothing is signed (that would need a secret), so a
// well-formed ID that this server never issued is indistinguishable from a real one.

export const MIN_SECONDS = 5;
export const MAX_SECONDS = 600;
export const DEFAULT_SECONDS = 180;

const RETENTION_MS = 24 * 60 * 60 * 1000;
// Requests may reach different machines, so allow a little clock difference.
const CLOCK_SKEW_MS = 60 * 1000;
const TASK_ID = /^v1\.([1-9]\d{12})\.([1-9]\d{0,2})\.[0-9a-f]{32}$/;

export function isValidSeconds(value) {
  return Number.isInteger(value) && value >= MIN_SECONDS && value <= MAX_SECONDS;
}

export function createTaskId(startMs, seconds) {
  const random = crypto.getRandomValues(new Uint8Array(16));
  const hex = Array.from(random, (b) => b.toString(16).padStart(2, "0")).join("");
  return `v1.${startMs}.${seconds}.${hex}`;
}

/** Returns { startMs, seconds, dueMs, ttlMs }, or { error } when the ID is unusable. */
export function parseTaskId(taskId, nowMs) {
  const match = typeof taskId === "string" ? TASK_ID.exec(taskId) : null;
  if (!match) return { error: "Task not found" };

  const startMs = Number(match[1]);
  const seconds = Number(match[2]);
  if (!isValidSeconds(seconds) || startMs > nowMs + CLOCK_SKEW_MS) {
    return { error: "Task not found" };
  }

  const ttlMs = seconds * 1000 + RETENTION_MS;
  if (nowMs > startMs + ttlMs) return { error: "Task has expired" };
  return { startMs, seconds, dueMs: startMs + seconds * 1000, ttlMs };
}
