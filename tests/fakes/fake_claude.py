"""A stand-in for the `claude` executable, used by tests/test_snapshot.py. Copied to <tmp>/bin/claude with a shebang.

- `claude --version`                     → prints a fixed version.
- `claude -p <prompt> --output-format json …` → prints a fixed result JSON (sleeps first if the prompt contains SLOW).
- `claude --session-id <id> --name <n> … -- <prompt>` (interactive) → behaves like an idle Claude Code window:
  writes a transcript (the prompt, a fixed answer, a turn end), registers itself in $FLEETDECK_REGISTRY_DIR (default ~/.claude/sessions — a
  window launched through a terminal doesn't get FLEETDECK_* variables) with an
  inbox socket, answers every socket message the same way, and on SIGTERM removes its registration and exits.
Only the record shapes fleetdeck reads are written. Timestamps are real; the snapshot test normalizes them."""
import json
import os
import signal
import socket
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

VERSION = "2.1.345"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _headless(argv: list[str]) -> None:
    prompt = argv[argv.index("-p") + 1]
    if "SLOW" in prompt:
        time.sleep(120)
    print(json.dumps({"type": "result", "is_error": False, "result": f"fake answer: {prompt[:40]}",
                      "session_id": "00000000-0000-4000-8000-0000000000aa", "num_turns": 1,
                      "duration_ms": 1234, "total_cost_usd": 0.0012}))


def _interactive(argv: list[str]) -> None:
    sid = argv[argv.index("--session-id") + 1]
    name = argv[argv.index("--name") + 1]
    prompt = argv[argv.index("--") + 1]
    cwd = os.getcwd()
    proj = Path(os.environ.get("FLEETDECK_PROJECTS_DIR") or Path(os.environ["HOME"]) / ".claude/projects") / cwd.replace("/", "-").replace(".", "-")
    proj.mkdir(parents=True, exist_ok=True)
    transcript = proj / f"{sid}.jsonl"
    lock = threading.Lock()

    def write(*recs: dict) -> None:
        with lock, open(transcript, "a") as fh:
            for r in recs:
                fh.write(json.dumps({"sessionId": sid, "cwd": cwd, "timestamp": _now(), **r}) + "\n")

    def answer(text: str) -> None:
        write({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}},
              {"type": "system", "subtype": "turn_duration", "durationMs": 10})

    write({"type": "user", "entrypoint": "cli", "message": {"role": "user", "content": prompt}})
    answer(f"fake reply to: {prompt.splitlines()[0][:60]}")

    sock_dir = Path(os.environ["HOME"]) / ".s"
    sock_dir.mkdir(exist_ok=True)
    sock_path = str(sock_dir / f"{sid[:8]}.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    srv.listen(4)

    def serve() -> None:
        while True:
            conn, _ = srv.accept()
            with conn:
                data = b""
                while not data.endswith(b"\n"):
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
            msg = json.loads(data)
            content = msg["message"]["content"]
            body = content.split(">\n", 1)[1].rsplit("\n</cross-session-message>", 1)[0]
            write({"type": "user", "origin": {"kind": "peer", "name": "fleetdeck", "body": body, "msg_id": msg["msg_id"]},
                   "message": {"role": "user", "content": content}})
            answer(f"fake reply to peer: {body.splitlines()[0][:60]}")

    threading.Thread(target=serve, daemon=True).start()

    stat = Path("/proc/self/stat").read_text()
    reg = Path(os.environ.get("FLEETDECK_REGISTRY_DIR") or Path(os.environ["HOME"]) / ".claude/sessions") / f"{os.getpid()}.json"
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text(json.dumps({
        "pid": os.getpid(), "sessionId": sid, "procStart": stat.rsplit(")", 1)[1].split()[19], "name": name,
        "status": "idle", "cwd": cwd, "kind": "interactive", "version": VERSION, "peerProtocol": 1,
        "messagingSocketPath": sock_path}))

    def stop(*_):
        reg.unlink(missing_ok=True)
        os.unlink(sock_path)
        os._exit(0)

    signal.signal(signal.SIGTERM, stop)
    while True:
        time.sleep(1)


def main(argv: list[str]) -> None:
    if argv[:1] == ["--version"]:
        print(f"{VERSION} (Claude Code)")
    elif "-p" in argv:
        _headless(argv)
    else:
        _interactive(argv)


if __name__ == "__main__":
    main(sys.argv[1:])
