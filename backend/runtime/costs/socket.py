"""Account for a native Codex turn without retaining the conversation or RPC ids."""

import time
from dataclasses import dataclass, field
from uuid import uuid4

import database as db
from insights import projected_feeds
from model_facts import SyncSettings
from price_feeds import select_prices
from price_feeds.rates import price_id
from usage import Usage

from . import budgets, ledger
from .models import CostCall
from .pricing import REVIEW_TTL, ZERO


@dataclass
class Turn:
    key: str
    request_id: str | int
    price: object
    started: float = field(default_factory=time.monotonic)
    usage: Usage = field(default_factory=Usage)
    searches: set = field(default_factory=set)


class Socket:
    """One in-flight turn per thread. Socket turns have no enforceable output ceiling."""

    def __init__(self, meter, binding, account):
        self.meter = meter
        self.account = account
        self.binding = binding
        self.sync = SyncSettings()
        self.models = {}
        self.active = {}
        self.previous = {}

    async def start(self, params, request_id):
        thread = params["threadId"]
        if thread in self.active or any(
            v.request_id == request_id for v in self.active.values()
        ):
            return "turn_in_progress"
        model = params.get("model") or self.models.get(thread)
        if model and (
            not isinstance(model, str) or not model.isprintable() or len(model) > 256
        ):
            return "invalid_model"
        meter = self.meter
        async with db.AsyncSession(meter.engine) as s, s.begin():
            _, error = await meter.authorized(s)
            if error:
                return error
            binding = self.binding
            info = {"subscription": not self.account.api}
            if self.account.api:
                if not model:
                    return "explicit_model_required"
                override = await s.get(
                    db.ModelOverride, (meter.owner, self.account.name, model)
                )
                if override:
                    info.update(
                        values=override.data,
                        sources=dict.fromkeys(override.data, "Override"),
                        overrides=override.data,
                    )
            model = model or "~unattributed"
            contract = binding.resolve(model) if binding else None
            now = time.time()
            # Native API turns bypass the HTTP inventory snapshot. Look up
            # only their exact public ID in the same worker snapshots.
            if (
                self.account.api
                and binding
                and binding.provider == "openai"
                and not binding.subscription
                and self.sync.metadata_public_sync
            ):
                key = price_id(binding.provider, model)
                feeds = await projected_feeds(s, set(), {key})
                reviewed = (
                    contract.prices
                    if contract and contract.reviewed + REVIEW_TTL > now
                    else ()
                )
                if public := select_prices(
                    feeds, key, now, self.sync.metadata_price_seconds, reviewed
                ):
                    source = public["source"]
                    info.update(
                        public_prices=public, times={source: feeds[source].checked}
                    )
            price = ledger.calculator(binding, model, info, "chat", {}, "codex", now)
            item = CostCall(
                owner=meter.owner,
                trace_id=uuid4().hex,
                ordinal=0,
                role="answer",
                created=now,
                token_id=meter.identifier,
                provider="openai",
                connection=self.account.name,
                connection_id=binding.connection_id if binding else None,
                channel=price.channel,
                model=model,
                canonical=contract.model_id if contract else None,
                offering=contract.offering_id if contract else None,
                operation="chat",
                source="socket",
                details={
                    "quote_issue": "codex" if self.account.api else None,
                    "rates": price.rates,
                    "day": price.day,
                    "catalog": contract.revision if contract else None,
                    "creator": contract.creator if contract else None,
                },
            )
            if error := await budgets.hold(
                s, meter, item, None if self.account.api else ZERO
            ):
                return error
            turn = Turn(item.id, request_id, price)
        self.models[thread] = model
        self.active[thread] = turn
        return None

    async def handle(self, msg):
        if "error" in msg and "method" not in msg:
            for thread, turn in list(self.active.items()):
                if msg.get("id") == turn.request_id:
                    await self.finish(thread, "failed")
            return
        params = msg.get("params") or {}
        thread = params.get("threadId")
        turn = self.active.get(thread)
        if not turn:
            return
        if msg.get("method") == "thread/tokenUsage/updated":
            # Thread totals accumulate over multiple turns and may repeat.
            counts = (params.get("tokenUsage") or {}).get("total") or {}
            prev = self.previous.get(thread, {})

            def delta(k):
                n = counts.get(k)
                if type(n) is int and prev.get(k, 0) <= n <= 10**12:
                    return n - prev.get(k, 0)

            turn.usage.update(
                prompt_tokens=delta("inputTokens"),
                completion_tokens=delta("outputTokens"),
                total_tokens=delta("totalTokens"),
                prompt_tokens_details={"cached_tokens": delta("cachedInputTokens")},
                completion_tokens_details={
                    "reasoning_tokens": delta("reasoningOutputTokens")
                },
            )
        elif msg.get("method") == "item/completed":
            item = params.get("item") or {}
            if item.get("type") == "webSearch":
                turn.searches.add(item.get("id"))
        elif msg.get("method") == "turn/completed":
            outcome = (params.get("turn") or {}).get("status")
            await self.finish(
                thread, outcome if outcome in ("completed", "failed") else "interrupted"
            )

    async def finish(self, thread, outcome):
        turn = self.active.pop(thread)
        u = turn.usage
        previous = self.previous.setdefault(thread, {})
        for k, n in (
            ("inputTokens", u.get("prompt_tokens")),
            ("outputTokens", u.get("completion_tokens")),
            ("totalTokens", u.get("total_tokens")),
            (
                "cachedInputTokens",
                u.get("prompt_tokens_details", {}).get("cached_tokens"),
            ),
            (
                "reasoningOutputTokens",
                u.get("completion_tokens_details", {}).get("reasoning_tokens"),
            ),
        ):
            if n is not None:
                previous[k] = previous.get(k, 0) + n
        if turn.searches:
            turn.price.count("searches", len(turn.searches))
        receipt = turn.price.receipt(u, interrupted=outcome != "completed")
        async with db.AsyncSession(self.meter.engine) as s, s.begin():
            item = await s.get(CostCall, turn.key, with_for_update=True)
            if item and item.state == "pending":
                await budgets.change(
                    s,
                    self.meter.identity,
                    item,
                    amount=receipt.amount,
                    state=receipt.state,
                )
                item.tokens = u.get("total_tokens")
                item.details = {**item.details, **receipt.details}
                item.outcome = outcome
                item.success = outcome == "completed"
                item.elapsed_ms = round((time.monotonic() - turn.started) * 1000)
                item.savings = receipt.savings

    async def close(self):
        for thread in list(self.active):
            await self.finish(thread, "interrupted")
