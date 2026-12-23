"""One owner per process-local fill. Only the owner can settle a group."""

import asyncio
from dataclasses import dataclass, field
from itertools import count
from time import time_ns
from typing import Literal, Protocol

from .store import Record


@dataclass(frozen=True, slots=True)
class Outcome:
    kind: Literal["ready", "retry", "independent", "failed", "invalidated"]
    record: Record | None = None
    code: str | None = None
    status: int = 503


@dataclass(eq=False, slots=True)
class Group:
    key: str
    tags: set[str]
    generation: int
    result: asyncio.Future[Outcome]
    followers: int = 0
    reserved: int = 0
    dispatched: bool = False
    invalidated: bool = False
    traces: set[str] = field(default_factory=set)


@dataclass(frozen=True, slots=True)
class Claim:
    group: Group
    leader: bool


class InFlightCoordinator(Protocol):
    def acquire(self, key: str, tags: set[str]) -> Claim | None: ...
    def dispatch(self, claim: Claim) -> None: ...
    async def wait(
        self, claim: Claim, timeout: float | None, *, hold: bool = False
    ) -> Outcome: ...
    def release(self, claim: Claim) -> None: ...
    def reserve(self, claim: Claim, size: int) -> bool: ...
    def current(self, claim: Claim) -> bool: ...
    def finish(self, claim: Claim, result: Outcome) -> None: ...
    def purge(self, tag: str) -> None: ...
    def supersede(self, key: str, generation: int) -> None: ...
    def reject(self, trace: str) -> None: ...
    def close(self) -> None: ...


class LocalCoordinator:
    def __init__(
        self,
        max_groups: int = 512,
        max_followers: int = 64,
        max_bytes: int = 32 * 1024**2,
    ) -> None:
        self.max_groups = max_groups
        self.max_followers = max_followers
        self.max_bytes = max_bytes
        self.reserved = 0
        self.pending: dict[str, Group] = {}
        self.delivering: set[Group] = set()
        self.sequence = count(time_ns())

    def acquire(self, key: str, tags: set[str]) -> Claim | None:
        group = self.pending.get(key)
        if group:
            if group.followers >= self.max_followers:
                return None
            group.followers += 1
            return Claim(group, False)
        if (
            len(self.pending) >= self.max_groups
            or len(self.pending) + len(self.delivering) >= 2 * self.max_groups
        ):
            return None
        group = Group(
            key,
            set(tags),
            next(self.sequence),
            asyncio.get_running_loop().create_future(),
        )
        self.pending[key] = group
        return Claim(group, True)

    def current(self, claim: Claim) -> bool:
        return claim.leader and self.pending.get(claim.group.key) is claim.group

    def dispatch(self, claim: Claim) -> None:
        if self.current(claim):
            claim.group.dispatched = True

    def reserve(self, claim: Claim, size: int) -> bool:
        if not self.current(claim) or size < 0 or self.reserved + size > self.max_bytes:
            return False
        self.reserved += size
        claim.group.reserved += size
        return True

    def _release(self, group: Group) -> None:
        self.reserved -= group.reserved
        group.reserved = 0
        self.delivering.discard(group)

    async def wait(
        self, claim: Claim, timeout: float | None, *, hold: bool = False
    ) -> Outcome:
        group = claim.group
        keep = False
        try:
            async with asyncio.timeout(timeout):
                result = await asyncio.shield(group.result)
            keep = hold
            return Outcome("invalidated") if group.invalidated else result
        finally:
            if not keep:
                self.release(claim)

    def release(self, claim: Claim) -> None:
        group = claim.group
        group.followers -= 1
        if not group.followers and group.result.done():
            self._release(group)

    def finish(self, claim: Claim, result: Outcome) -> None:
        if not self.current(claim):
            return
        group = self.pending.pop(claim.group.key)
        if group.followers and result.kind == "ready":
            self.delivering.add(group)
        else:
            self._release(group)
        group.result.set_result(result)

    def invalidate(self, group: Group) -> None:
        group.invalidated = True
        self.finish(Claim(group, True), Outcome("invalidated"))

    def supersede(self, key: str, generation: int) -> None:
        # A refresh and an ordinary miss can run at the same time. The store's
        # generation check alone cannot help once the winner has been removed.
        group = self.pending.get(key)
        if group and group.generation < generation:
            self.invalidate(group)

    def purge(self, tag: str) -> None:
        for group in (*self.pending.values(), *self.delivering):
            if tag in group.tags:
                self.invalidate(group)

    def reject(self, trace: str) -> None:
        for group in (*self.pending.values(), *self.delivering):
            if trace in group.traces:
                self.invalidate(group)

    def close(self) -> None:
        for group in (*self.pending.values(), *self.delivering):
            self.invalidate(group)
            self._release(group)
