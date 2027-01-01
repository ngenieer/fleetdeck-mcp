import { DurableObject } from "cloudflare:workers";

import { handleRequest } from "./app.js";
import { Watches } from "./watches.js";

/** The one object of a deployment: all watches and waits. Everything is in storage, nothing only in memory. */
export class Relay extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.watches = new Watches(ctx.storage.sql);
  }

  async signal(args) {
    const result = this.watches.signal(args, Date.now());
    if (result.accepted) await this.#cleanUpBy(result.delete_at);
    return result;
  }

  heartbeat(args) {
    return this.watches.heartbeat(args, Date.now());
  }

  wait(args) {
    return this.watches.wait(args, Date.now());
  }

  getTask(taskId) {
    return this.watches.getTask(taskId, Date.now());
  }

  cancelTask(taskId) {
    return this.watches.cancelTask(taskId, Date.now());
  }

  async alarm() {
    const next = this.watches.purge(Date.now());
    if (next !== null) await this.#cleanUpBy(next);
  }

  async #cleanUpBy(time) {
    const current = await this.ctx.storage.getAlarm();
    if (current === null || time < current) await this.ctx.storage.setAlarm(time);
  }
}

export default {
  fetch(request, env) {
    return handleRequest(request, env, () => env.RELAY.getByName("relay"));
  },
};
