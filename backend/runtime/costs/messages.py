"""Safe explanations shared by the API, Playground, queued jobs and native turns."""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any

from fastapi import HTTPException

REASONS = {
    "missing_prices": "This model has no current token prices. Add input and output rates in Models or choose a priced model.",
    "missing_input_price": "The input token price is missing. Add it in Models or choose a model with input and output prices.",
    "missing_output_price": "The output token price is missing. Add it in Models or choose a model with input and output prices.",
    "variable_rate": "No single rate applies to this request. Check the model’s pricing rules or choose a model with fixed rates.",
    "search": "Web search fees can’t be predicted in advance. Turn off web search or use a model that includes search at no extra cost.",
    "codex": "Codex API turns have no fixed output limit. Use a direct API model with an output limit or a subscription account.",
    "output_limit": "The maximum output length is unknown. Set an output token limit and try again.",
    "tier": "The price depends on the service tier. Select a tier with a known price or choose another model.",
    "resolution": "The price depends on the output size. Choose a specific size with a known price.",
    "quality": "The price depends on image quality. Choose a quality level with a known price.",
    "image_input": "The cost of the uploaded images can’t be predicted. Remove the images or choose a model with fixed input image prices.",
    "image_output": "This model has no fixed price for the requested image. Choose a model and size with a fixed image price.",
    "video_output": "The maximum video cost is unknown. Choose a model with a fixed price per video or a known rate for the requested duration.",
    "duration": "The price depends on video length. Choose a duration with a known price.",
    "media_input": "The cost of the attached audio or video can’t be predicted. Remove the attachment or use a local model.",
    "audio_output": "The audio cost can’t be predicted before generation. Choose text output or use a local model.",
    "hosted": "The cost of the hosted video container can’t be predicted. Choose a video model with a fixed price.",
    "external_billing": "The provider bills part of this request separately. Choose a model with a known total price.",
    "classifier": "The router can’t estimate the cost of the classification step. Check the classifier’s rates or use an alias without a classifier.",
    "evaluator": "The router can’t estimate the cost of the review step. Check the reviewer’s rates or use an alias without a reviewer.",
}
UNBOUNDED = "The gateway couldn’t estimate the maximum cost. Choose a model with current prices and a fixed output limit."
LIMITS = {
    "limit_reached": "You’ve reached your spending limit. Wait for the budget to reset or review the limit in Budgets.",
    "funds_reserved": "Other requests have reserved the remaining budget. Wait for them to finish or review reservations in Budgets.",
    "request_too_large": "This request could exceed the entire budget. Reduce the output limit or choose a lower-cost model.",
    "insufficient_budget": "This request could cost more than your remaining budget. Choose a lower-cost model or wait for the budget to reset.",
}


def explanation(
    code: str | None, reason: str | None = None, reset_at: int | None = None
) -> dict[str, Any]:
    if code == "cost_budget_exhausted":
        reason = reason if reason in LIMITS else "insufficient_budget"
        return {
            "message": LIMITS[reason],
            "cost_reason": reason,
            **({"reset_at": reset_at} if reset_at else {}),
        }
    if code != "cost_unbounded":
        return {}
    fields = {
        "message": "Your budget blocked this request. "
        + REASONS.get(reason or "", UNBOUNDED)
    }
    if reason in REASONS:
        fields["cost_reason"] = reason
    return fields


class Blocked(HTTPException):
    def __init__(self, reason: str | None = None, reset_at: int | None = None) -> None:
        self.cost_reason = reason
        self.reset_at = reset_at
        if reset_at:
            wait = max(1, reset_at - int(time.time()))
            super().__init__(
                429, "cost_budget_exhausted", headers={"Retry-After": str(wait)}
            )
        else:
            super().__init__(400, "cost_unbounded")


def common(reasons: Iterable[str | None]) -> str | None:
    """Do not blame one option when a pool has several different blockers."""
    unique = set(reasons)
    return unique.pop() if len(unique) == 1 else None
