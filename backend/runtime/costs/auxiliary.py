"""Estimate outstanding classifier and evaluator calls before ranking answers."""

import intent
from fastapi import HTTPException


def _planned_calls(run, cfg, decision, prompt):
    if decision:
        _, payload = intent.prepare(cfg, decision, prompt)
        yield "classifier", decision, payload
    if reviewer := run.alias.evaluator:
        # The answer length is unknown. Quote the minimum review here and
        # the full request again before dispatch.
        yield (
            "evaluator",
            reviewer,
            intent.review(reviewer, run.messages, {"choices": []}),
        )


def answer_budget(run, *, cfg, decision, prompt, registered, rules, quote_for):
    """Return the alias with remaining spend and the calls for scoped budget checks."""
    alias = run.alias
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
