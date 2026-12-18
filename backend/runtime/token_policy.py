"""Per-credential grants narrow the current project at request time."""

import asyncio
import time
from datetime import UTC, datetime
from typing import Literal

from pydantic import Field, model_validator
from settings import Strict


class Policy(Strict):
    connections: list[str] | None = Field(default=None, max_length=128)
    models: list[str] | None = Field(default=None, max_length=512)
    expires: int | None = Field(default=None, gt=0, le=253402300799)
    rpm: int | None = Field(default=None, ge=1, le=10000)
    budget: int | None = Field(default=None, ge=1, le=10**12)
    period: Literal["day", "month"] = "month"
    paused: bool = False

    @model_validator(mode="after")
    def valid(self):
        if self.models is not None and (
            not self.models
            or any(not 1 <= len(m) <= 256 or not m.isprintable() for m in self.models)
        ):
            raise ValueError("Invalid model selection")
        return self

    def active(self):
        return not self.paused and (self.expires is None or self.expires > time.time())

    def restricted(self):
        return (
            self.connections is not None
            or self.models is not None
            or self.rpm
            or self.budget
        )

    def narrow(self, project, accounts):
        if self.connections is None:
            return project
        allowed = set(self.connections)
        pins = frozenset(
            name
            for name in accounts
            if "codex/" + name in allowed and (not project.pin or name == project.pin)
        )
        sources = [
            name
            for name in project.providers
            if (bool(pins) if name == "codex" else "provider/" + name in allowed)
        ]
        return project.model_copy(update={"pin": pins, "providers": sources})

    def validate_access(self, cfg, project):
        p = cfg.projects[project]
        if self.expires is not None and self.expires <= time.time():
            raise ValueError("Expiration must be in the future")
        if self.connections is not None:
            possible = {"provider/" + n for n in p.providers if n != "codex"}
            if "codex" in p.providers:
                possible.update(
                    "codex/" + n for n in cfg.accounts if not p.pin or n == p.pin
                )
            if not self.connections or set(self.connections) - possible:
                raise ValueError("Choose connections available to this project")


def window(period, now):
    return datetime.fromtimestamp(now, UTC).strftime(
        "%Y-%m-%d" if period == "day" else "%Y-%m"
    )


def usage(activity, period, now):
    return (
        activity.get(period, {})
        if activity.get(period, {}).get("window") == window(period, now)
        else {}
    )


def describe(t):
    policy = Policy.model_validate(t.policy)
    current = usage(t.activity, policy.period, time.time())
    return {
        "id": t.id,
        "name": t.label,
        "created": t.created,
        "project": t.project,
        "policy": policy.model_dump(),
        "pending": bool(
            policy.budget
            and t.activity.get("pending")
            and window(policy.period, t.activity["pending"])
            == window(policy.period, time.time())
        ),
        "last_used": t.activity.get("last_used"),
        "requests": t.activity.get("requests", 0),
        "used": current.get("tokens", 0),
        "unreported": current.get("unreported", 0),
    }


class Meter:
    """Count chat requests and reported token usage, including streaming responses."""

    def __init__(self, engine, token, revision):
        self.owner = token.owner
        self.revision = revision
        self.connection = None
        self.report = None
        self.engine = engine
        self.digest = token.digest
        self.identifier = token.id
        self.policy = token.policy
        self.project = token.project
        from measurements import Observation

        self.observation = Observation()
        self.stats = {}
        self.started = 0
        self.sent = False

    def begin(self, continuation=False):
        """The classifier already consumed the request slot on a continuation.
        Revalidate grants and reserve the remaining budget for the answer.
        """
        import database as db

        with db.Session(self.engine) as s, s.begin():
            # Match the workspace-before-token lock order of permission changes.
            revision = s.exec(
                db.select(db.Workspace.revision)
                .where(db.Workspace.id == self.owner)
                .with_for_update(read=True)
            ).first()
            if revision != self.revision:
                return "workspace_changed"
            t = s.get(db.ApiToken, self.digest, with_for_update=True)
            if not t or t.policy != self.policy or t.project != self.project:
                return "invalid_api_key"
            p = Policy.model_validate(t.policy)
            if not p.active():
                return "invalid_api_key"
            now = time.time()
            a = dict(t.activity)
            recent = [x for x in a.get("recent", []) if x > now - 60] if p.rpm else []
            if not continuation and p.rpm and len(recent) >= p.rpm:
                return "token_rate_limit"
            period = usage(a, p.period, now)
            if p.budget:
                if period.get("tokens", 0) >= p.budget or period.get("unreported"):
                    return "token_budget_exhausted"
                if a.get("pending") and window(p.period, a["pending"]) == window(
                    p.period, now
                ):
                    return "token_budget_pending"
                a["pending"] = now
            self.started = now
            t.activity = {
                **a,
                "requests": a.get("requests", 0) + int(not continuation),
                "last_used": int(now),
                "recent": [*recent, now] if p.rpm and not continuation else recent,
            }
        return None

    def finish(self):
        import database as db

        self.observation.check_output()
        with db.Session(self.engine) as s, s.begin():
            total = self.stats.get("total_tokens")
            if type(total) is not int or total <= 0:
                total = 0
            if self.connection and (
                self.sent or self.report or self.observation.dispatched
            ):
                from connection_usage import record

                record(s, self, total)
            t = s.exec(
                db.select(db.ApiToken)
                .where(db.ApiToken.id == self.identifier)
                .with_for_update()
            ).first()
            if not t:
                return
            a = dict(t.activity)
            if a.get("pending") == self.started:
                a.pop("pending")
            for period in ("day", "month"):
                if window(period, self.started) != window(period, time.time()):
                    continue
                old = usage(a, period, self.started)
                a[period] = {
                    "window": window(period, self.started),
                    "tokens": old.get("tokens", 0) + total,
                    "unreported": old.get("unreported", 0)
                    + int(self.sent and not total),
                }
            t.activity = a

    async def close(self):
        await asyncio.shield(asyncio.to_thread(self.finish))
