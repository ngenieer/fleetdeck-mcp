// The real relay code (relay/src) on 127.0.0.1, with Node's SQLite in place of the Durable Object's. Prints its port.
// Keys come from CONNECTOR_KEY and SIGNAL_KEY. Ends when stdin closes.
import { createServer } from "node:http";
import { DatabaseSync } from "node:sqlite";

import { handleRequest } from "../../relay/src/app.js";
import { Watches } from "../../relay/src/watches.js";

const db = new DatabaseSync(":memory:");
const watches = new Watches({
  exec(query, ...params) {
    const rows = db.prepare(query).all(...params);
    return { toArray: () => rows };
  },
});
const store = Object.fromEntries(
  ["signal", "heartbeat", "wait", "getTask", "cancelTask"].map((name) => [
    name,
    async (args) => watches[name](args, Date.now()),
  ]),
);
console.log = () => {}; // the relay's own log lines; stdout is for the port

const server = createServer(async (req, res) => {
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  const request = new Request(`http://127.0.0.1${req.url}`, {
    method: req.method,
    headers: req.headers,
    body: chunks.length ? Buffer.concat(chunks) : undefined,
  });
  const response = await handleRequest(request, process.env, () => store);
  res.writeHead(response.status, Object.fromEntries(response.headers));
  res.end(await response.text());
});
server.listen(0, "127.0.0.1", () => process.stdout.write(`${server.address().port}\n`));
process.stdin.resume().on("end", () => process.exit(0));
