"""Opt-in prompt hints. No inference, prefix editing or cache storage happens here."""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any, Protocol

from concurrency.async_work import compute
from config.settings import Provider
from costs import ledger
from providers.anthropic import Anthropic

from .keys import digest, text_only

if TYPE_CHECKING:
    from identity.token_policy import Meter


# Exact official chat endpoints are checked separately. Do not send provider
# extensions for an unknown model or an endpoint with a similar hostname.
OPENAI_CHAT = re.compile(
    r"(?:gpt-(?:4o|4\.1|5|6)(?:\.\d+)?|o[134])(?:-(?:mini|nano|pro))?"
)
OPENAI_DATE = re.compile(r"-\d{4}-\d{2}-\d{2}\Z")
CLAUDE_FAMILIES = (
    re.compile(r"anthropic/claude-3(?:\.[57])?-(?:haiku|sonnet|opus)"),
    re.compile(r"anthropic/claude-(?:haiku|sonnet|opus)-[45](?:\.\d+)?"),
)
CLAUDE_DATE = re.compile(r"-\d{8}$")


def _supports_claude_write(model: str) -> bool:
    dated = CLAUDE_DATE.search(model)
    if dated:
        try:
            date.fromisoformat(dated.group()[1:])
        except ValueError:
            return False
        model = model[: dated.start()]
    return any(family.fullmatch(model) for family in CLAUDE_FAMILIES)


@dataclass(slots=True)
class Hint:
    kind: str
    headers: dict[str, str] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)
    write: bool = False
    reason: str | None = None


class PromptCacheAdapter(Protocol):
    def supports(self, provider: Provider, model: str) -> bool: ...
    def apply(self, key: str, session: bool) -> Hint: ...


class OpenAI:
    def supports(self, provider: Provider, model: str) -> bool:
        return provider.openai_api and bool(
            OPENAI_CHAT.fullmatch(OPENAI_DATE.sub("", model))
        )

    def apply(self, key: str, session: bool) -> Hint:
        return Hint(
            "session" if session else "prefix", payload={"prompt_cache_key": key}
        )


class OpenRouter:
    def supports(self, provider: Provider, model: str) -> bool:
        return provider.openrouter_api

    def apply(self, key: str, session: bool) -> Hint:
        if session:
            return Hint("session", headers={"x-session-id": key})
        return Hint("prefix", payload={"prompt_cache_key": key})


class Claude:
    def supports(self, provider: Provider, model: str) -> bool:
        return (
            provider.provider_id in (None, "anthropic")
            and provider.base_url.rstrip("/") == Anthropic.url
            and model.startswith("claude-")
        )

    def apply(self, key: str, session: bool) -> Hint:
        # Claude accepts explicit breakpoints only, never a session key.
        return Hint("none")


ADAPTERS: tuple[PromptCacheAdapter, ...] = (OpenRouter(), OpenAI(), Claude())


def prefix(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    instructions = []
    for message in messages:
        if message["role"] not in ("system", "developer"):
            break
        instructions.append(message)
    return instructions


def write_covered(
    meter: Meter, info: dict[str, Any], payload: dict[str, Any], expected_provider: str
) -> bool:
    if meter.run is None or meter.run.project is None or meter.connection is None:
        return False
    binding = meter.registry.get(meter.connection)
    pricing = ledger.calculator(
        binding, payload["model"], info, "chat", payload, "chat", time.time()
    )
    return (
        pricing.provider == expected_provider
        and pricing.channel == "api"
        and pricing.quote(
            ledger.input_bound(payload),
            meter.run.project.max_tokens,
            require_cache_write=True,
        )
        is not None
    )


def plan(
    adapter: PromptCacheAdapter,
    provider: Provider,
    meter: Meter,
    info: dict[str, Any],
    original: dict[str, Any],
) -> Hint:
    if meter.run is None or meter.connection is None:
        return Hint("none", reason="unsupported_target")
    run = meter.run
    flow = run.reuse
    if flow is None:
        return Hint("none", reason="unsupported_target")
    instructions = prefix(original["messages"])
    session = run.chat_id or flow.options.session
    if run.alias and not run.alias.session_affinity:
        session = None
    if not session and not any(m["content"].strip() for m in instructions):
        return Hint("none", reason="no_stable_prefix")
    binding = meter.registry.get(meter.connection)
    key = digest(
        meter.digest,
        "prompt-session" if session else "prompt-prefix",
        meter.owner,
        meter.identifier,
        meter.project,
        meter.policy,
        flow.config.version,
        asdict(flow.effective),
        run.source,
        run.report["requested"],
        run.report.get("variant"),
        run.alias_path,
        meter.connection,
        binding.connection_id if binding else None,
        original["model"],
        session or instructions,
    )
    hint = adapter.apply(key, bool(session))
    if not flow.effective.writes:
        return hint
    return _explicit_write(hint, adapter, provider, meter, info, original, instructions)


def _explicit_write(
    hint: Hint,
    adapter: PromptCacheAdapter,
    provider: Provider,
    meter: Meter,
    info: dict[str, Any],
    original: dict[str, Any],
    instructions: list[dict[str, Any]],
) -> Hint:
    native = isinstance(adapter, Claude)
    if not native and (
        not provider.openrouter_api or not _supports_claude_write(original["model"])
    ):
        hint.reason = "unsupported_write"
        return hint
    index = next(
        (
            i
            for i in reversed(range(len(instructions)))
            if instructions[i]["role"] == "system"
            and instructions[i]["content"].strip()
        ),
        None,
    )
    if index is None:
        hint.reason = "no_system_instruction"
        return hint
    messages = list(original["messages"])
    messages[index] = {
        **messages[index],
        "content": [
            {
                "type": "text",
                "text": messages[index]["content"],
                "cache_control": {"type": "ephemeral"},
            }
        ],
    }
    if write_covered(
        meter,
        info,
        {**original, **hint.payload, "messages": messages},
        "anthropic" if native else "openrouter",
    ):
        if native:
            hint.kind = "prefix"
        hint.payload["messages"] = messages
        hint.write = True
    else:
        hint.reason = "write_price_unavailable"
    return hint


async def prepare(
    provider: Provider,
    protocol: str,
    meter: Meter,
    info: dict[str, Any],
    original: dict[str, Any],
    data: dict[str, Any],
    headers: dict[str, str],
) -> tuple[dict[str, Any], dict[str, str], dict[str, Any]]:
    """Return fresh wire fields and the same augmentation for budget admission."""
    if provider.openrouter_api:
        headers = {**headers, "X-OpenRouter-Cache": "false"}
    run = meter.run
    if run is None:
        return data, headers, original
    flow = run.reuse
    if (
        meter.role != "answer"
        or not flow
        or not flow.eligible
        or run.batch
        or run.report.get("benchmark")
        or not text_only(original)
        or protocol not in ("chat", "messages")
        or not flow.effective.prompt
        or flow.options.prompt_bypass
    ):
        return data, headers, original
    adapter = next(
        (a for a in ADAPTERS if a.supports(provider, original["model"])), None
    )
    hint = (
        await compute(plan, adapter, provider, meter, info, original)
        if adapter
        else Hint("none", reason="unsupported_target")
    )
    run.report["prompt_cache"] = meter.call["prompt_cache"] = {
        "hint": hint.kind,
        "explicit_write": hint.write,
        **({"reason": hint.reason} if hint.reason else {}),
    }
    return (
        {**data, **hint.payload},
        {**headers, **hint.headers},
        {**original, **hint.payload} if hint.payload else original,
    )
