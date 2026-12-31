"""Account for a native Codex turn without retaining the conversation or RPC ids."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from catalog_sync import public_models
from catalog_sync.insights import projected_feeds
from catalog_sync.model_facts import SyncSettings
from observability.usage import Usage, valid_count
from price_feeds import select_prices, supplemental_tiers
from price_feeds.rates import price_id
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

from . import budgets, ledger
from .models import CostCall
from .pricing import ZERO, Pricing
from .rates import private_rates, reviewed_rates
from .settlement import BudgetSettlement, pending

if TYPE_CHECKING:
    from identity.token_policy import Meter
    from inference.pool import Account
    from model_registry.resolve import Binding, Contract


class TurnUsage(Usage):
    """Convert cumulative thread counters to usage for one turn."""

    counters = (
        ("inputTokens", "prompt_tokens", None),
        ("outputTokens", "completion_tokens", None),
        ("totalTokens", "total_tokens", None),
        ("cachedInputTokens", "cached_tokens", "prompt_tokens_details"),
        ("reasoningOutputTokens", "reasoning_tokens", "completion_tokens_details"),
    )

    def observe(self, counts: dict[str, Any], previous: dict[str, int]) -> None:
        update: dict[str, Any] = {}
        for key, name, group in self.counters:
            value = counts.get(key)
            baseline = previous.get(key, 0)
            if not valid_count(value) or value < baseline:
                continue
            target = update.setdefault(group, {}) if group else update
            target[name] = value - baseline
        self.update(update)

    def advance(self, previous: dict[str, int]) -> None:
        for key, name, group in self.counters:
            source = self.get(group, {}) if group else self
            if (value := source.get(name)) is not None:
                previous[key] = previous.get(key, 0) + value


@dataclass
class Turn:
    key: str
    request_id: str | int
    price: Pricing
    started: float = field(default_factory=time.monotonic)
    usage: TurnUsage = field(default_factory=TurnUsage)
    searches: set[str | None] = field(default_factory=set)


class Socket:
    """One in-flight turn per thread. Socket turns have no enforceable output ceiling."""

    def __init__(self, meter: Meter, binding: Binding | None, account: Account) -> None:
        self.meter = meter
        self.account = account
        self.binding = binding
        self.sync = SyncSettings()
        self.models: dict[str, str] = {}
        self.active: dict[str, Turn] = {}
        self.previous: dict[str, dict[str, int]] = {}

    async def start(self, params: dict[str, Any], request_id: str | int) -> str | None:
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
        async with AsyncSession(meter.engine) as s, s.begin():
            _, error = await meter.authorized(s)
            if error:
                return error
            if self.account.api and not model:
                return "explicit_model_required"
            model = model or "~unattributed"
            contract = self.binding.resolve(model) if self.binding else None
            now = time.time()
            info = await self._pricing_info(s, model, contract, now)
            price = ledger.calculator(
                self.binding, model, info, "chat", {}, "codex", now
            )
            item = self._intent(model, contract, price, now)
            if error := await budgets.hold(
                s, meter, item, None if self.account.api else ZERO
            ):
                return error
            turn = Turn(item.id, request_id, price)
        self.models[thread] = model
        self.active[thread] = turn
        return None

    async def _pricing_info(
        self, s: AsyncSession, model: str, contract: Contract | None, now: float
    ) -> dict[str, Any]:
        if not self.account.api:
            return {"subscription": True}
        override = await s.get(
            db.ModelOverride, (self.meter.owner, self.account.name, model)
        )
        info = private_rates(override.data) if override else {}
        binding = self.binding
        # Native API turns bypass HTTP inventory. Only use the exact public ID.
        if (
            binding
            and binding.provider == "openai"
            and not binding.subscription
            and self.sync.metadata_public_sync
        ):
            key = price_id(binding.provider, model)
            if key is None:
                return info
            feeds = await projected_feeds(s, set(), {key})
            feed = feeds.get(public_models.SOURCE)
            reference = (
                public_models.lookup(feed.data, key, now, self.sync) if feed else None
            )
            public = select_prices(
                feeds,
                key,
                now,
                self.sync.metadata_price_seconds,
                reviewed_rates(contract, now),
                reference=reference,
            )
            if public:
                source = public["source"]
                checked = (
                    reference.price_checked
                    if reference and source == public_models.SOURCE
                    else feeds[source].checked
                )
                tiers = supplemental_tiers(
                    feeds, key, now, self.sync.metadata_price_seconds, public
                )
                times = {
                    table["source"]: feeds[table["source"]].checked for table in tiers
                }
                info.update(
                    public_prices=public,
                    tier_prices=tiers,
                    times={source: checked, **times},
                )
        return info

    def _intent(
        self, model: str, contract: Contract | None, price: Pricing, now: float
    ) -> CostCall:
        meter = self.meter
        binding = self.binding
        return CostCall(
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

    async def _fail_request(self, request_id: object) -> None:
        for active_thread, active_turn in self.active.copy().items():
            if request_id == active_turn.request_id:
                await self.finish(active_thread, "failed")

    async def handle(self, msg: dict[str, Any]) -> None:
        if "error" in msg and "method" not in msg:
            await self._fail_request(msg.get("id"))
            return
        params = msg.get("params")
        if not isinstance(params, dict):
            return
        thread = params.get("threadId")
        if not isinstance(thread, str):
            return
        turn = self.active.get(thread)
        if not turn:
            return
        match msg.get("method"), params:
            case "thread/tokenUsage/updated", {
                "tokenUsage": {"total": dict() as counts}
            }:
                # Thread totals accumulate over multiple turns and may repeat.
                turn.usage.observe(counts, self.previous.get(thread, {}))
            case "item/completed", {"item": {"type": "webSearch"} as item}:
                identifier = item.get("id")
                if identifier is None or isinstance(identifier, str):
                    turn.searches.add(identifier)
            case "turn/completed", _:
                result = params.get("turn")
                outcome = result.get("status") if isinstance(result, dict) else None
                await self.finish(
                    thread,
                    outcome if outcome in ("completed", "failed") else "interrupted",
                )

    async def finish(self, thread: str, outcome: str) -> None:
        turn = self.active.pop(thread)
        u = turn.usage
        u.advance(self.previous.setdefault(thread, {}))
        if turn.searches:
            turn.price.count("searches", len(turn.searches))
        receipt = turn.price.receipt(u, interrupted=outcome != "completed")
        async with AsyncSession(self.meter.engine) as s, s.begin():
            if item := await pending(s, turn.key):
                settlement = BudgetSettlement(item, s, self.meter.identity)
                await settlement.apply(receipt, u, outcome == "completed")
                item.outcome = outcome
                item.elapsed_ms = round((time.monotonic() - turn.started) * 1000)

    async def close(self) -> None:
        for thread in self.active.copy():
            await self.finish(thread, "interrupted")
