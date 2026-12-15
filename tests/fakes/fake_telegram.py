"""A fake Telegram Bot API for the out-of-band approval tests (docs/oob-approval.md): records what would be sent and
lets a test press the buttons. Nothing leaves the machine."""
import json
import threading
import time
from pathlib import Path

CHAT = 7001


class FakeAPI:
    """auto="a"/"d": press Approve/Deny on each new message shortly after it is sent (needs .svc set)."""

    def __init__(self, error, auto=None, svc=None, delay=0.1):
        # error: the ChannelError class of the fleetdeck.approvals module the test uses (each test file imports its
        # own copy of the fleetdeck modules, so the class can't be imported here once)
        self.error, self.auto, self.svc, self.delay = error, auto, svc, delay
        self.sent, self.edits, self.answers, self.queue = [], [], [], []
        self.fail_send = self.fail_poll = None
        self.chat = "private"
        self.webhook = False  # True: getWebhookInfo reports a webhook
        self.webhook_checks = 0
        self.mid, self.uid = 100, 0

    def webhook_active(self):
        self.webhook_checks += 1
        if self.fail_send:
            raise self.error(self.fail_send)
        return self.webhook

    def chat_type(self, chat_id):
        if self.fail_send:
            raise self.error(self.fail_send)
        return self.chat

    def send(self, chat_id, text, keyboard=None):
        if self.fail_send:
            raise self.error(self.fail_send)
        self.mid += 1
        self.sent.append({"chat_id": chat_id, "text": text, "keyboard": keyboard, "message_id": self.mid})
        if self.auto and self.svc is not None:
            upd, mid = self.press(self.auto), self.mid
            threading.Timer(self.delay, lambda: self._press_when_recorded(upd, mid)).start()
        return self.mid

    def _press_when_recorded(self, upd, mid, timeout=5.0):
        """Press only once the server has stored this message's id on its request, as a real owner can only press a
        message after it is on the phone. Pressing on a fixed timer raced the server's save under load (flaky in CI)."""
        end = time.monotonic() + timeout
        d = Path(self.svc.root) / "approvals"
        while time.monotonic() < end:
            for f in d.glob("*.json"):
                try:
                    if json.loads(f.read_text()).get("message_id") == mid:
                        self.svc.handle_update(upd)
                        return
                except (OSError, ValueError):
                    pass
            time.sleep(0.01)

    def edit(self, chat_id, message_id, text):
        self.edits.append((message_id, text))

    def answer(self, callback_id, text):
        self.answers.append((callback_id, text))

    def updates(self, offset, timeout):
        if self.fail_poll:
            raise self.error(self.fail_poll)
        out = [u for u in self.queue if offset is None or u["update_id"] >= offset]
        self.queue = []
        return out

    def nonce(self, i=-1):
        return self.sent[i]["keyboard"][0][0]["callback_data"].split(":")[2]

    def press(self, action="a", i=-1, nonce=None, message_id=None, chat=CHAT, user=CHAT, data=None):
        self.uid += 1
        msg = {"message_id": message_id if message_id is not None else self.sent[i]["message_id"], "chat": {"id": chat}}
        return {"update_id": self.uid, "callback_query": {"id": f"cb{self.uid}", "from": {"id": user}, "message": msg,
                                                           "data": data if data is not None else f"fd1:{action}:{nonce or self.nonce(i)}"}}
