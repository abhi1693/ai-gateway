"""Bounded monotonic timings. Never put request bodies or headers in the timeline."""

import secrets
import time
from collections.abc import Iterator
from typing import Any, TypedDict

from starlette.types import Scope


class Step(TypedDict):
    name: str
    start_ms: int
    duration_ms: int


class CallLink(TypedDict):
    role: str
    index: int
    connection: str | None
    target: str | None
    alias_path: list[str]
    start_ms: int


class Timeline:
    def __init__(self) -> None:
        self.id = secrets.token_hex(8)
        self.started = time.monotonic()
        self.unix_ns = time.time_ns()
        self.steps: list[Step] = []
        self.saved_steps = 0
        self.calls: list[CallLink] = []
        self.reset_decisions: list[str] = []
        self.error: str | None = None
        self.provider_status: int | None = None
        self.provider_error: dict[str, Any] | None = None
        self.cost_reason: str | None = None
        self.streaming = False
        self.queue_wait_ms: int | None = None

    def offset(self, at: float | None = None) -> int:
        return max(
            0,
            round(((at if at is not None else time.monotonic()) - self.started) * 1000),
        )

    def mark(self, name: str, start: float, end: float | None = None) -> None:
        if len(self.steps) < 96:
            begin = self.offset(start)
            self.steps.append(
                {
                    "name": name,
                    "start_ms": begin,
                    "duration_ms": max(0, self.offset(end) - begin),
                }
            )

    def snapshot(self) -> dict[str, Any]:
        self.saved_steps = len(self.steps)
        info: dict[str, Any] = {
            "request_id": self.id,
            "streaming": self.streaming,
            "steps": list(self.steps),
            "calls": list(self.calls),
            "error": self.error,
        }
        if self.queue_wait_ms is not None:
            info["queue_wait_ms"] = self.queue_wait_ms
        if self.provider_status is not None:
            info["provider_status"] = self.provider_status
        if self.provider_error:
            info["provider_error"] = self.provider_error
        if self.reset_decisions:
            info["reset_decisions"] = list(self.reset_decisions)
        return info


def recorded_steps(
    monitor: dict[str, Any] | None, delivery: dict[str, Any] | None
) -> Iterator[Step]:
    # The asynchronous observation only stores work performed after the
    # journal snapshot, usually settlement and the final response write.
    yield from (monitor or {}).get("steps", ())
    yield from (delivery or {}).get("trailing_steps", ())


def mark(scope: Scope, name: str, start: float) -> None:
    if timeline := scope.get("timeline"):
        timeline.mark(name, start)
