"""Alias candidate checks using the availability snapshot taken before ranking."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from config.settings import Alias, Settings
from inference import policies
from inference.pool import Limits
from media import content_files
from protocols import claude_messages, grok_responses
from protocols.registry import Native
from protocols.responses import Responses
from providers import Capabilities
from providers.registry import catalog_adapter

UNSUPPORTED_REQUEST = "Unsupported request"


def can_translate(
    protocol: str, data: "dict[str, Any]", model: str, limit: int
) -> bool:
    """Use dispatch's translators for dry runs and alias filtering."""
    if protocol == "messages":
        translate = claude_messages.translate
    elif protocol == "responses":
        translate = grok_responses.translate
    else:
        return True
    try:
        translate({**data, "model": model, "max_tokens": limit}, "max_tokens")
    except (TypeError, KeyError, AttributeError, ValueError, RecursionError):
        return False
    return True


@dataclass(frozen=True, slots=True)
class CandidateChecks:
    cfg: Settings
    active: dict[str, int]
    limits: dict[str, Limits | None]
    cooling: dict[tuple[str, str], int]
    max_tokens: int
    dimensions: Sequence[tuple[int, int]]
    budgeted: bool
    failed_targets: set[tuple[str, str]]
    has_schema: bool
    support_for: Callable[[str, str], Capabilities]
    native: Native | None = None
    batch_supported: Callable[[str, str, dict[str, Any]], bool] | None = None

    def blocked(
        self, name: str, model: str, options: dict[str, Any], effective: Alias
    ) -> str | None:
        if self.batch_supported is not None and (
            not self.batch_supported(name, model, options)
            or effective.evaluator
            or effective.decision
        ):
            return "Batch unsupported"
        if plan := options.get("_embedding"):
            if (
                plan.token_ids
                and catalog_adapter(self.cfg.providers[name]).text_inputs_only
            ):
                return "Token ID inputs unsupported"
            if (name, model) in self.failed_targets:
                return "Already failed"
            return self._availability(name, model)
        return self._generation_issue(name, model, options, effective)

    def _generation_issue(
        self, name: str, model: str, options: dict[str, Any], effective: Alias
    ) -> str | None:
        caps = self.support_for(name, model).for_request(options)
        unsupported = caps.unsupported(
            options,
            bool(
                self.budgeted
                or effective.max_total_tokens
                or effective.max_tokens_per_call
            ),
            max_tokens=self.max_tokens,
            dimensions=self.dimensions,
        )
        if (name, model) in self.failed_targets:
            return "Already failed"
        if issue := self._output_issue(caps, options, effective, unsupported):
            return issue
        if issue := self._availability(name, model):
            return issue
        return self._protocol_issue(name, model, options, caps, unsupported)

    def _protocol_issue(
        self,
        name: str,
        model: str,
        options: dict[str, Any],
        caps: Capabilities,
        unsupported: str | None,
    ) -> str | None:
        subscription = name in self.cfg.accounts
        protocol = "codex" if subscription else caps.protocol
        # Hosted search cannot be silently discarded on a Responses route.
        if self.native and "web_search_options" in options:
            return UNSUPPORTED_REQUEST
        if self.native:
            provider = self.cfg.providers.get(name)
            if provider and self.native.matches(provider):
                return UNSUPPORTED_REQUEST if unsupported else None
            if Responses.translation_error(self.native.body, protocol, options):
                return UNSUPPORTED_REQUEST
        if subscription:
            return None
        if unsupported:
            return UNSUPPORTED_REQUEST
        if not can_translate(caps.protocol, options, model, self.max_tokens):
            return UNSUPPORTED_REQUEST
        return None

    def _availability(self, name: str, model: str) -> str | None:
        if (name, model) in self.cooling or (name, "") in self.cooling:
            return "Connection cooling down"
        if name in self.cfg.accounts:
            limits = self.limits.get(name)
            if not limits:
                return "Subscription unavailable"
            return "Quota exhausted" if limits.exhausted else None
        if self.active[name] >= self.cfg.providers[name].concurrency:
            return "Connection busy"
        return None

    def _output_issue(
        self,
        caps: Capabilities,
        options: dict[str, Any],
        effective: Alias,
        unsupported: str | None,
    ) -> str | None:
        if unsupported == "unsupported_reasoning_effort":
            return "Unsupported reasoning effort"
        if "image" in options.get("modalities", ()) and (
            policies.requires_text(effective) or self.has_schema
        ):
            return "image_requires_unstructured_alias"
        if caps.video_only and (
            policies.requires_text(effective)
            or (effective.validate_output and self.has_schema)
        ):
            return "unsupported_video_request"
        if unsupported in content_files.FILE_ERRORS:
            return unsupported
        return None
