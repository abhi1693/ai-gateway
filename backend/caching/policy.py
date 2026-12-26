"""Resolve defaults once per request and narrow them for the selected path."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal, Self

from config.settings import CacheMode, CachePolicy, CacheTTL, Strict
from pydantic import Field, model_validator

KiB = 1024
MiB = 1024 * KiB
Policy = Literal["off", "opt_in", "on"]
Override = Literal["inherit", "off", "opt_in", "on"]


class CacheSettings(Strict):
    """Built-in defaults and limits. Saved UI policies control each account."""

    response_cache_policy: Policy = "opt_in"
    prompt_cache_policy: Policy = "opt_in"
    response_cache_mode: CacheMode = "exact"
    response_cache_ttl_seconds: CacheTTL = 300
    response_cache_max_bytes: int = Field(default=256 * MiB, ge=1, le=2**40)
    response_cache_max_entry_bytes: int = Field(default=512 * KiB, ge=1)

    @model_validator(mode="after")
    def check_size(self) -> Self:
        if self.response_cache_max_entry_bytes > self.response_cache_max_bytes:
            raise ValueError("Maximum entry size exceeds the router memory limit")
        return self


class Defaults(Strict):
    response: Override = "inherit"
    prompt: Override = "inherit"
    mode: CacheMode | None = None
    ttl_seconds: CacheTTL | None = None


def inherited(operator: Policy, account: Override, workspace: Override) -> Policy:
    if "off" in (operator, account, workspace):
        return "off"
    return next(value for value in (workspace, account, operator) if value != "inherit")


@dataclass(frozen=True, slots=True)
class Effective:
    response: bool
    prompt: bool
    writes: bool
    mode: CacheMode
    ttl_seconds: int
    connection_id: str

    def restrict(self, children: Iterable[CachePolicy], ttl: int | None) -> "Effective":
        """Child routes and per-request limits may only narrow the selected policy."""
        reuse, hint, writes = self.response, self.prompt, self.writes
        mode, lifetime = self.mode, self.ttl_seconds
        for child in children:
            if child.response.policy == "off" or child.response.connection_id not in (
                None,
                self.connection_id,
            ):
                reuse = False
            if child.response.mode == "deduplicate":
                mode = "deduplicate"
            lifetime = min(lifetime, child.response.ttl_seconds or lifetime)
            if child.prompt.policy == "off":
                hint = False
            if child.prompt.allow_explicit_writes is False:
                writes = False
        return Effective(
            reuse,
            hint,
            hint and writes,
            mode,
            min(lifetime, ttl or lifetime),
            self.connection_id,
        )


def _enabled(default: Policy, override: Override) -> bool:
    return default != "off" and (
        override == "on" or (override == "inherit" and default == "on")
    )


def resolve(
    operator: CacheSettings,
    account: Defaults | None = None,
    workspace: Defaults | None = None,
    entry: CachePolicy | None = None,
    children: Iterable[CachePolicy] = (),
    *,
    connection_id: str = "local",
    ttl: int | None = None,
) -> Effective:
    account = account or Defaults()
    workspace = workspace or Defaults()
    entry = entry or CachePolicy()
    response = inherited(
        operator.response_cache_policy, account.response, workspace.response
    )
    prompt = inherited(operator.prompt_cache_policy, account.prompt, workspace.prompt)
    reuse = _enabled(response, entry.response.policy)
    hint = _enabled(prompt, entry.prompt.policy)
    writes = entry.prompt.allow_explicit_writes is True
    mode = (
        entry.response.mode
        or workspace.mode
        or account.mode
        or operator.response_cache_mode
    )
    lifetime = (
        entry.response.ttl_seconds
        or workspace.ttl_seconds
        or account.ttl_seconds
        or operator.response_cache_ttl_seconds
    )
    connection_id = entry.response.connection_id or connection_id
    base = Effective(reuse, hint, hint and writes, mode, lifetime, connection_id)
    return base.restrict(children, ttl)
