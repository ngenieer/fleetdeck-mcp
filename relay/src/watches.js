// The stored state and every rule about it. Needs only `sql.exec(query, ...params).toArray()` and a time in ms, so it
// runs the same inside the Durable Object and in the tests. No method awaits, so each one is atomic there.

const FINAL_STATES = [
  "done",
  "failed",
  "cancelled",
  "interrupted",
  "prompt_refused",
  "window_closed",
  "timeout",
];
const STOP_STATES = ["needs_user", "needs_user_startup"];
/** What fleetdeck may report. `lost` is missing on purpose: only the relay concludes it. */
export const SIGNAL_STATES = ["working", ...STOP_STATES, ...FINAL_STATES];

export const DEFAULT_LEASE_S = 15 * 60;
export const MAX_LEASE_S = 60 * 60;
export const DEFAULT_WATCH_S = 6 * 60 * 60;
export const MAX_WATCH_S = 6 * 24 * 60 * 60; // below Claude's seven-day tracking limit

const RETENTION_MS = 24 * 60 * 60 * 1000;
const MAX_WATCHES = 1000;
const MAX_WAITS_PER_WATCH = 20;

const isFinal = (state) => FINAL_STATES.includes(state);

function randomHex(bytes) {
  const random = crypto.getRandomValues(new Uint8Array(bytes));
  return Array.from(random, (b) => b.toString(16).padStart(2, "0")).join("");
}

/** Why a wait on this watch should end now, or null while it should go on. */
function outcomeOf(watch, after, now) {
  const { state, seq } = watch;
  if (isFinal(state) || (STOP_STATES.includes(state) && seq > after)) {
    return { state, seq, at: watch.changed_at };
  }
  const end = Math.min(watch.lease_until, watch.ends_at);
  if (now < end) return null;
  return { state: watch.ends_at <= watch.lease_until ? "timeout" : "lost", seq, at: end };
}

export class Watches {
  constructor(sql) {
    this.sql = sql;
    sql.exec(`CREATE TABLE IF NOT EXISTS watches (
      watch_id TEXT PRIMARY KEY, seq INTEGER NOT NULL, state TEXT NOT NULL, changed_at INTEGER NOT NULL,
      lease_until INTEGER NOT NULL, ends_at INTEGER NOT NULL, delete_at INTEGER NOT NULL)`);
    sql.exec(`CREATE TABLE IF NOT EXISTS waits (
      task_id TEXT PRIMARY KEY, watch_id TEXT NOT NULL, after_seq INTEGER NOT NULL, created_at INTEGER NOT NULL,
      ended_at INTEGER, outcome_state TEXT, outcome_seq INTEGER, outcome_at INTEGER)`);
    sql.exec("CREATE INDEX IF NOT EXISTS waits_by_watch ON waits (watch_id)");
  }

  #rows(query, ...params) {
    return this.sql.exec(query, ...params).toArray();
  }

  #watch(watchId, now) {
    return this.#rows("SELECT * FROM watches WHERE watch_id = ? AND delete_at > ?", watchId, now)[0];
  }

  /** True while some wait on the watch hasn't been told an outcome. */
  #hasOpenWait(watchId) {
    return (
      this.#rows("SELECT 1 AS n FROM waits WHERE watch_id = ? AND ended_at IS NULL LIMIT 1", watchId).length > 0
    );
  }

  signal({ watch_id, seq, state, lease_s, max_s }, now) {
    let watch = this.#watch(watch_id, now);
    let accepted = false;

    if (!watch) {
      this.purge(now);
      if (this.#rows("SELECT COUNT(*) AS n FROM watches")[0].n >= MAX_WATCHES) return { full: true };
      const endsAt = now + max_s * 1000;
      const deleteAt = (isFinal(state) ? now : endsAt) + RETENTION_MS;
      this.sql.exec(
        "INSERT INTO watches VALUES (?, ?, ?, ?, ?, ?, ?)",
        watch_id, seq, state, now, now + lease_s * 1000, endsAt, deleteAt,
      );
      accepted = true;
    } else if (seq > watch.seq && !isFinal(watch.state)) {
      this.sql.exec(
        "UPDATE watches SET seq = ?, state = ?, changed_at = ?, lease_until = ?, delete_at = ? WHERE watch_id = ?",
        seq, state, state === watch.state ? watch.changed_at : now, now + lease_s * 1000,
        isFinal(state) ? now + RETENTION_MS : watch.delete_at, watch_id,
      );
      accepted = true;
    }

    watch = this.#watch(watch_id, now);
    return {
      accepted,
      seq: watch.seq,
      state: watch.state,
      waiting: this.#hasOpenWait(watch_id),
      delete_at: watch.delete_at,
    };
  }

  heartbeat({ watch_ids, lease_s }, now) {
    const known = [];
    const unknown = [];
    for (const id of watch_ids) {
      const watch = this.#watch(id, now);
      if (!watch) {
        unknown.push(id);
        continue;
      }
      // Never shortens a lease, so a replayed or overtaken heartbeat does no harm.
      const until = now + lease_s * 1000;
      if (!isFinal(watch.state) && until > watch.lease_until) {
        this.sql.exec("UPDATE watches SET lease_until = ? WHERE watch_id = ?", until, id);
      }
      known.push({ watch_id: id, state: watch.state, waiting: this.#hasOpenWait(id) });
    }
    return { known, unknown };
  }

  /** One of { unknown }, { outcome }, { open } (client can't take a task), { full } or { task }. */
  wait({ watch_id, after, declared }, now) {
    const watch = this.#watch(watch_id, now);
    if (!watch) return { unknown: true };
    const outcome = outcomeOf(watch, after, now);
    if (outcome) return { outcome };
    if (!declared) return { open: true };

    const count = this.#rows("SELECT COUNT(*) AS n FROM waits WHERE watch_id = ?", watch_id)[0].n;
    if (count >= MAX_WAITS_PER_WATCH) return { full: true };
    const taskId = `t_${randomHex(16)}`;
    this.sql.exec(
      "INSERT INTO waits (task_id, watch_id, after_seq, created_at) VALUES (?, ?, ?, ?)",
      taskId, watch_id, after, now,
    );
    return { task: this.getTask(taskId, now) };
  }

  getTask(taskId, now) {
    const wait = this.#rows("SELECT * FROM waits WHERE task_id = ?", taskId)[0];
    const watch = wait && this.#watch(wait.watch_id, now);
    if (!watch) return null;

    if (wait.ended_at === null) {
      const outcome = outcomeOf(watch, wait.after_seq, now);
      // Stored when first reported: a finished task must not change, even if the computer comes back.
      if (outcome) this.#endWait(wait, outcome, now);
    }
    return {
      task_id: taskId,
      status:
        wait.ended_at === null ? "working" : wait.outcome_state === null ? "cancelled" : "completed",
      created_at: wait.created_at,
      updated_at: wait.ended_at ?? wait.created_at,
      delete_at: watch.delete_at,
      outcome:
        wait.outcome_state === null
          ? null
          : { state: wait.outcome_state, seq: wait.outcome_seq, at: wait.outcome_at },
    };
  }

  /** Ends this wait only; the watch and the work go on. A wait that already ended stays as it is. */
  cancelTask(taskId, now) {
    const task = this.getTask(taskId, now);
    if (!task) return false;
    if (task.status === "working") this.#endWait({ task_id: taskId }, null, now);
    return true;
  }

  #endWait(wait, outcome, now) {
    wait.ended_at = now;
    wait.outcome_state = outcome?.state ?? null;
    wait.outcome_seq = outcome?.seq ?? null;
    wait.outcome_at = outcome?.at ?? null;
    this.sql.exec(
      "UPDATE waits SET ended_at = ?, outcome_state = ?, outcome_seq = ?, outcome_at = ? WHERE task_id = ?",
      wait.ended_at, wait.outcome_state, wait.outcome_seq, wait.outcome_at, wait.task_id,
    );
  }

  /** Deletes what is past its time; returns when to come back, or null when nothing is left. */
  purge(now) {
    this.sql.exec("DELETE FROM waits WHERE watch_id IN (SELECT watch_id FROM watches WHERE delete_at <= ?)", now);
    this.sql.exec("DELETE FROM watches WHERE delete_at <= ?", now);
    return this.#rows("SELECT MIN(delete_at) AS next FROM watches")[0].next;
  }
}
