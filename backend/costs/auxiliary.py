"""Estimate outstanding classifier and evaluator calls before ranking answers."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from inference import intent

from .models import CostBudget, CostPeriod

if TYPE_CHECKING:
    from config.settings import Alias, DecisionModel, Settings
    from inference.execution import Execution
    from model_registry.resolve import Binding


def _planned_calls(
    run: Execution, cfg: Settings, decision: DecisionModel | None, prompt: str
) -> Iterator[tuple[str, DecisionModel, dict[str, Any]]]:
    if decision:
        _, payload = intent.prepare(cfg, decision, prompt)
        yield "classifier", decision, payload
    if run.alias and (reviewer := run.alias.evaluator):
        # The answer length is unknown. Quote the minimum review here and
        # the full request again before dispatch.
        yield (
            "evaluator",
            reviewer,
            intent.review(reviewer, run.messages, {"choices": []}),
        )


def answer_budget(
    run: Execution,
    *,
    cfg: Settings,
    decision: DecisionModel | None,
    prompt: str,
    registered: dict[str, Binding],
    rules: list[tuple[CostBudget, CostPeriod]],
    quote_for: Callable[..., tuple[Decimal | None, str | None]],
) -> tuple[Alias, list[tuple[Binding | None, str, Decimal | None, str]]]:
    """Return the alias with remaining spend and the calls for scoped budget checks."""
    alias = run.alias
    if alias is None:
        raise ValueError("An alias is required to budget auxiliary calls")
    if alias.max_cost_usd is None and not rules:
        return alias, []

    costs = []
    for role, target, payload in _planned_calls(run, cfg, decision, prompt):
        quote, _ = quote_for(
            target.connection,
            target.model,
            {**payload, "model": target.model},
            decision="questions" in payload,
        )
        costs.append((registered.get(target.connection), target.model, quote, role))

    if alias.max_cost_usd is None:
        return alias, costs
    remaining = alias.max_cost_usd - run.cost()
    for _, _, quote, _ in costs:
        if quote is None:
            raise HTTPException(400, "auxiliary_cost_unavailable_or_exceeded")
        remaining -= float(quote)
    if remaining < 0:
        raise HTTPException(400, "auxiliary_cost_unavailable_or_exceeded")
    return alias.model_copy(update={"max_cost_usd": remaining}), costs
