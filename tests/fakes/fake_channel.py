"""A third approval channel that exists only in the tests ("pager"): proves a channel can be added through the
registry alone (docs/oob-approval.md §7b). It meets fleetdeck.approval_channels.base.ApprovalChannel."""


class PagerChannel:
    name, via, where, label = "pager", "pager", "on the pager", "pager"
    title, asked_where, ask_priority = "the test pager", "on their pager", 2
    ENV = "FLEETDECK_TEST_PAGER"

    def __init__(self, fail=False):
        self.fail, self.hub, self.stopped = fail, None, False
        self.shown, self.finished, self.withdrawn = {}, [], []

    @classmethod
    def from_settings(cls, env, given, tuning):
        if "pager" in given:
            ch = given["pager"]
            return ch, {"configured": ch is not None, "problem": None}
        if env.get(cls.ENV) == "1":
            return cls(), {"configured": True, "problem": None}
        return None, {"configured": False, "problem": None}

    @classmethod
    def describe(cls, env, ch, report):
        return {"configured": report["configured"], "open": len(ch.shown) if ch is not None else 0}

    def status(self):
        return {"available": True, "reason": None}

    def attach(self, hub):
        self.hub = hub

    def ask(self, rec, nonce):
        if self.fail:
            return False, "failed (test)"
        self.shown[rec["request_id"]] = rec
        return True, "paged"

    def withdraw(self, rid):
        self.withdrawn.append(rid)

    def finish(self, rec):
        self.finished.append(rec["request_id"])
        self.shown.pop(rec["request_id"], None)

    def failing_since(self, t):
        return False

    def stop(self):
        self.stopped = True

    # the owner's answer, as the real channel would deliver it
    def press(self, rid, action="approve"):
        return self.hub.decide(rid, action, self.via)
