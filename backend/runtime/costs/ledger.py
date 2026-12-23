"""Attach a priced provider call to the existing authorization and journal transaction."""

import json
import time

import database as db
from async_work import compute
from sqlalchemy import update
from sqlmodel import select

from . import budgets, messages
from .models import CostCall
from .pricing import NON_METERED, ZERO, Pricing, conditions, day_at, money, price_book
from .settlement import BudgetSettlement, JournalSettlement, pending


def calculator(binding, model, info, operation, data, protocol, at):
    contract = binding.resolve(model) if binding else None
    channel = (
        "subscription"
        if (binding and binding.subscription) or info.get("subscription")
        else "local"
        if binding and binding.local
        else "api"
    )
    rates = [
        r
        for r in price_book(contract, info, at)
        if (r.get("tier") == "batch") == (protocol == "openai_batch")
    ]
    return Pricing(
        channel,
        binding.provider if binding else None,
        operation,
        rates,
        conditions(data, protocol),
        day_at(at),
    )


def input_bound(payload):
    from routing import input_estimate

    if "messages" in payload:
        return input_estimate(payload)
    return len(json.dumps(payload).encode()) + 64


async def prepare(meter, model, info, data, protocol, project):
    binding = meter.registry.get(meter.connection)
    meter.pricing = calculator(
        binding, model, info, meter.operation or "chat", data, protocol, time.time()
    )
    if protocol == "embeddings":
        meter.input_bound = data["_embedding"].total
        meter.output_bound = 0
    else:
        meter.input_bound = (
            await compute(input_bound, data) if meter.pricing.channel == "api" else 0
        )
        meter.output_bound = data.get(
            "max_tokens", data.get("max_completion_tokens", project.max_tokens)
        )
    if protocol in ("moderation", "rerank"):
        meter.output_bound = 0
    meter.unbounded = protocol == "codex"
    meter.stream_requested = bool(data.get("stream"))
    meter.call["subscription"] = meter.pricing.channel == "subscription"


def candidate_filter(
    rules, meter, registered, alias_name, additional, denials, *, can_count=None
):
    """Keep full denials for the final error while returning their public detail."""

    def financial(c, quote, issue):
        reason = check_rules(
            rules,
            meter,
            registered.get(c.connection),
            c.model,
            alias_name,
            c.alias_path,
            quote,
            issue,
            additional=additional,
        )
        if reason:
            # Defer only a potentially affordable answer to locked admission.
            # Never send prompts to unselected providers while ranking.
            if quote and reason.reset_at and can_count and can_count(c):
                target = registered.get(c.connection)
                candidate = _target(meter, target, c.model, alias_name, c.alias_path)
                matched = [(b, p) for b, p in rules if budgets.matches(b, candidate)]
                if budgets.count_margin(matched, quote) is not None and not check_rules(
                    rules,
                    meter,
                    target,
                    c.model,
                    alias_name,
                    c.alias_path,
                    ZERO,
                    additional=additional,
                ):
                    return None
            denials.append(reason)
            return reason.detail
        return None

    return financial


def _target(meter, source, name, alias, path):
    from types import SimpleNamespace

    return SimpleNamespace(
        owner=meter.owner,
        model=name,
        token_id=meter.identifier,
        connection_id=source.connection_id if source else None,
        provider=source.service if source else None,
        alias=alias,
        alias_path=path or [],
    )


def check_rules(
    rules, meter, binding, model, alias, alias_path, quote, issue=None, *, additional=()
):
    """Read-only prefilter. Sum planned calls only for the caps each would use."""
    if not rules:
        return None
    calls = [
        (_target(meter, binding, model, alias, alias_path), quote, issue),
        *(
            (_target(meter, source, name, alias, None), value, role)
            for source, name, value, role in additional
        ),
    ]
    denied = []
    now = time.time()
    for b, p in rules:
        values = [
            (value, reason) for call, value, reason in calls if budgets.matches(b, call)
        ]
        unknown = [reason for value, reason in values if value is None]
        total = None if unknown else sum((value for value, _ in values), ZERO)
        denied.append(budgets.denial(b, p, total, now, messages.common(unknown)))
    return budgets.binding_limit(denied)


def operation(data):
    if "_rerank" in data:
        return "reranking"
    if "_moderation" in data:
        return "moderation"
    if "_transcription" in data:
        return "transcription"
    if "_embedding" in data:
        return "embedding"
    return next(
        (m for m in ("image", "video", "audio") if m in (data.get("modalities") or ())),
        "chat",
    )


def prepare_intent(meter, now):
    if not hasattr(meter, "pricing"):
        return None
    run = meter.run
    price = meter.pricing
    model = meter.call["model"]
    binding = meter.registry.get(meter.connection)
    contract = binding.resolve(model) if binding else None
    price.day = day_at(now)
    quote = price.quote(
        meter.input_bound, meter.output_bound, unbounded=meter.unbounded
    )
    report = run.report
    item = CostCall(
        owner=meter.owner,
        trace_id=report["trace_id"],
        ordinal=meter.link["index"],
        role=meter.role,
        created=now,
        token_id=meter.identifier,
        provider=binding.service if binding else None,
        connection=meter.connection,
        connection_id=binding.connection_id if binding else None,
        channel=price.channel,
        model=model,
        canonical=contract.model_id if contract else None,
        offering=contract.offering_id if contract else None,
        operation=price.operation,
        alias=report["requested"] if run.alias else None,
        alias_path=meter.link["alias_path"],
        version=report.get("policy_id"),
        source=run.source,
        benchmark=bool(report.get("benchmark")),
        chat_id=run.chat_id,
        turn_id=run.turn_id,
        job_id=meter.claim.id if meter.claim else None,
        details={
            "day": price.day,
            "rates": price.rates,
            "options": price.options,
            "quote": money(quote),
            "quote_issue": price.issue,
            "catalog": contract.revision if contract else None,
            "creator": contract.creator if contract else None,
        },
    )
    item.reserved = quote or ZERO
    return item


def bind_intent(meter, item, now):
    """Use admission time even when waiting for the workspace spans UTC midnight."""
    if item is None:
        return None
    if item.details["day"] != day_at(now):
        item = prepare_intent(meter, now)
    else:
        item.created = now
    meter.cost_id = item.id
    meter.intent = item
    return item


def receipt(meter):
    price = meter.pricing
    obs = meter.observation
    if obs.images:
        price.count("images", obs.images)
    if meter.searches:
        price.count("searches", len(meter.searches))
    # An answer rejected by a validator is still a completed provider call.
    interrupted = obs.finished is None and (
        (
            getattr(meter, "stream_requested", False)
            and obs.provider_status in (None, 200)
        )
        or (
            not obs.provider_status
            and (obs.status in (0, 499, 504) or getattr(meter.run, "abort", None))
        )
    )
    result = price.receipt(meter.stats, interrupted=bool(interrupted))
    if obs.reported_model:
        result.details["reported_model"] = obs.reported_model
    if obs.provider_status:
        result.details["provider_http"] = obs.provider_status
    return result


def record_cost(record, cost):
    """Keep the precise receipt and the numeric estimate used by monitoring in sync."""
    record["cost"] = cost
    value = cost.get("usd")
    record["usage_estimate_usd"] = float(value) if value is not None else None


def describe(meter):
    if hasattr(meter, "pricing") and meter.observation.dispatched is not None:
        bill = receipt(meter)
        record_cost(meter.call, bill.summary())
        return bill


def summary(calls):
    bills = [c["cost"] for c in calls if c.get("cost")]
    if not bills:
        return {}
    metered = [c for c in bills if c["state"] not in NON_METERED]
    from decimal import Decimal

    amounts = [Decimal(c["usd"]) for c in bills if c["usd"] is not None]
    return {
        "usd": money(sum(amounts, ZERO)) if amounts else None,
        "calls": len(bills),
        "metered": len(metered),
        "unresolved": sum(c["state"] in budgets.INCOMPLETE for c in metered),
        "subscription": sum(c["state"] == "subscription" for c in bills),
        "local": sum(c["state"] == "local" for c in bills),
    }


async def _settlement(s, meter, controlled):
    if not getattr(meter, "cost_id", None):
        return None
    dispatched = meter.observation.dispatched is not None
    if dispatched and not controlled:
        item = meter.intent
        return JournalSettlement(item) if item and item.state == "pending" else None

    item = await pending(s, meter.cost_id)
    if item is None:
        return None
    if not dispatched:
        await budgets.change(s, meter.identity, item, amount=None, state="skipped")
        await s.delete(item)
        return None
    return BudgetSettlement(item, s, meter.identity)


async def settle(s, meter, bill, *, outcome, controlled=True):
    settlement = await _settlement(s, meter, controlled)
    if settlement is None:
        return None
    await _apply_receipt(settlement, meter, bill, outcome)
    meter.run.cost_ids[settlement.item.id] = meter.call
    if outcome is not None:
        meter.run.final_cost = True
    return settlement.parameters()


async def preview_settlement(meter, bill, outcome):
    """Leave the pending intent untouched until PostgreSQL accepts this path."""
    item = meter.intent.model_copy()
    await _apply_receipt(JournalSettlement(item), meter, bill, outcome)
    return item


async def _apply_receipt(settlement, meter, bill, outcome):
    item = settlement.item
    obs = meter.observation
    await settlement.apply(bill, meter.stats, obs.success)
    if obs.images:
        item.operation = "image"
    if outcome is not None:
        if outcome.get("retries"):
            item.details = {**item.details, "recovered": True}
        item.outcome = outcome["outcome"]
        item.elapsed_ms = outcome["elapsed_ms"]


async def finish(s, run):
    """Evaluator or buffered delivery can settle before the request outcome is known."""
    if getattr(run, "final_cost", False) or not getattr(run, "cost_ids", None):
        return
    last = next(reversed(run.cost_ids))
    for key, attempt in run.cost_ids.items():
        fields = {}
        if key == last:
            fields.update(
                outcome=run.report["outcome"], elapsed_ms=run.report["elapsed_ms"]
            )
            if run.report.get("retries"):
                fields["details"] = CostCall.details.concat({"recovered": True})
        if attempt.get("validation") == "evaluation_failed":
            fields["success"] = False
        if fields:
            await s.exec(update(CostCall).where(CostCall.id == key).values(**fields))


async def recover(engine, now):
    # A lost commit leaves intent intact. We cannot assume that a provider
    # never billed a call just because its process lost the final usage event.
    async with db.AsyncSession(engine) as s:
        stale = (
            select(CostCall.id, db.Workspace.identity)
            .join(db.Workspace)
            .where(
                CostCall.state == "pending",
                CostCall.created < now - 120,
                (CostCall.source != "socket") | (CostCall.created < now - 86400),
                ~select(db.AdmissionLease.trace_id)
                .where(
                    db.AdmissionLease.trace_id == CostCall.trace_id,
                    db.AdmissionLease.expires > now - 60,
                )
                .exists(),
            )
            .limit(500)
        )
        ids = (await s.exec(stale)).all()
    for key, who in ids:
        async with db.AsyncSession(engine) as s, s.begin():
            if row := await pending(s, key):
                state = row.channel if row.channel in NON_METERED else "unknown"
                await budgets.change(
                    s, who, row, amount=None, state=state, reserved=row.reserved
                )
                row.details = {
                    **row.details,
                    "reason": "Worker interrupted before settlement",
                }
                row.success = False
                row.outcome = "interrupted"
    return len(ids)
