"""Bounded monotonic timings. Never put request bodies or headers in the timeline."""

import secrets
import time


class Timeline:
    def __init__(self):
        self.id = secrets.token_hex(8)
        self.started = time.monotonic()
        self.unix_ns = time.time_ns()
        self.steps = []
        self.saved_steps = 0
        self.calls = []
        self.reset_decisions = []
        self.error = None
        self.streaming = False

    def offset(self, at=None):
        return max(
            0,
            round(((at if at is not None else time.monotonic()) - self.started) * 1000),
        )

    def mark(self, name, start, end=None):
        if len(self.steps) < 96:
            begin = self.offset(start)
            self.steps.append(
                {
                    "name": name,
                    "start_ms": begin,
                    "duration_ms": max(0, self.offset(end) - begin),
                }
            )

    def snapshot(self):
        self.saved_steps = len(self.steps)
        info = {
            "request_id": self.id,
            "streaming": self.streaming,
            "steps": list(self.steps),
            "calls": list(self.calls),
            "error": self.error,
        }
        if self.reset_decisions:
            info["reset_decisions"] = list(self.reset_decisions)
        return info


def recorded_steps(monitor, delivery):
    # The asynchronous observation only stores work performed after the
    # journal snapshot, usually settlement and the final response write.
    yield from (monitor or {}).get("steps", ())
    yield from (delivery or {}).get("trailing_steps", ())


def mark(scope, name, start):
    if timeline := scope.get("timeline"):
        timeline.mark(name, start)
