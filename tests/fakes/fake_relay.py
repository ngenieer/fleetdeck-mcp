"""A stand-in for the completion relay (relay/) on 127.0.0.1: checks signatures, keeps the same order rules, and records
every request. `mode` makes it fail: None | "down" (HTTP 503) | "hang" | a status code | a dict (that answer, HTTP 200).
`redirect`: None | (status, other URL)."""
import hashlib
import hmac
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FINALS = {"done", "failed", "cancelled", "interrupted", "prompt_refused", "window_closed", "timeout"}


class FakeRelay:
    def __init__(self, key: str, clock=time.time):
        self.key, self.clock, self.mode, self.redirect = key, clock, None, None
        self.watches: dict[str, dict] = {}
        self.requests: list[tuple[str, dict]] = []  # accepted signature, parsed body
        self.raw: list[str] = []                    # everything that arrived: paths, headers and bodies
        self.released = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # what a followed redirect turns a POST into
                outer.raw.append(f"GET {self.path}\n{self.headers}")
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.raw.append(f"{self.path}\n{self.headers}\n{body.decode()}")
                if outer.mode == "hang":
                    outer.released.wait(20)
                    return
                if outer.redirect:
                    self.send_response(outer.redirect[0])
                    self.send_header("Location", outer.redirect[1] + self.path)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status, answer = outer.answer(self.path, self.headers, body)
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.released.set()
        self.server.shutdown()
        self.server.server_close()

    def answer(self, path, headers, body):
        if self.mode == "down":
            return 503, {}
        if isinstance(self.mode, dict):
            return 200, self.mode
        if isinstance(self.mode, int):
            return self.mode, {}
        ts = headers.get("X-Fleetdeck-Timestamp") or ""
        text = "\n".join(("v1", ts, "POST", path, hashlib.sha256(body).hexdigest()))
        want = "v1=" + hmac.new(self.key.encode(), text.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want, headers.get("X-Fleetdeck-Signature") or ""):
            return 401, {"error": "signature"}
        if abs(self.clock() - int(ts)) > 300:
            return 401, {"error": "stale", "server_time": int(self.clock())}
        d = json.loads(body)
        self.requests.append((path, d))
        if path == "/v1/heartbeat":
            known = [i for i in d["watch_ids"] if i in self.watches]
            return 200, {"known": [{"watch_id": i, "state": self.watches[i]["state"], "waiting": False} for i in known],
                         "unknown": [i for i in d["watch_ids"] if i not in self.watches]}
        w = self.watches.get(d["watch_id"])
        accepted = w is None or (d["seq"] > w["seq"] and w["state"] not in FINALS)
        if accepted:
            w = self.watches[d["watch_id"]] = {"seq": d["seq"], "state": d["state"]}
        return 200, {"accepted": accepted, **w, "waiting": False}

    def signals(self, watch_id=None) -> list[str]:
        return [d["state"] for p, d in self.requests if p == "/v1/signal" and watch_id in (None, d["watch_id"])]
