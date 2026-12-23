"""Apply a provider receipt to a pending ledger entry."""

from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Any

from sqlmodel.ext.asyncio.session import AsyncSession

from . import budgets
from .balances import INCOMPLETE
from .models import CostCall
from .pricing import ZERO, Receipt

SETTLE_FIELDS = (
    "usd",
    "reserved",
    "savings",
    "tokens",
    "state",
    "success",
    "details",
    "outcome",
    "operation",
    "elapsed_ms",
)


async def pending(session: AsyncSession, key: str) -> CostCall | None:
    item = await session.get(CostCall, key, with_for_update=True)
    return item if item and item.state == "pending" else None


class Settlement(ABC):
    def __init__(self, item: CostCall) -> None:
        self.item = item

    async def apply(self, bill: Receipt, usage: dict[str, Any], success: bool) -> None:
        item = self.item
        # An incomplete receipt only releases the amount already accounted for.
        remaining = ZERO
        if bill.state in INCOMPLETE:
            remaining = max(ZERO, item.reserved - (bill.amount or ZERO))
        await self.charge(bill, remaining)
        item.details = {**item.details, **bill.details}
        item.tokens = usage.get("total_tokens")
        item.success = success
        item.savings = bill.savings

    def parameters(self) -> dict[str, Any] | None:
        """Only journal-backed changes require additional SQL parameters."""
        return None

    @abstractmethod
    async def charge(self, bill: Receipt, remaining: Decimal) -> None:
        """Record the charge and residual reservation together."""


class BudgetSettlement(Settlement):
    def __init__(self, item: CostCall, session: AsyncSession, identity: str) -> None:
        super().__init__(item)
        self.session = session
        self.identity = identity

    async def charge(self, bill: Receipt, remaining: Decimal) -> None:
        await budgets.change(
            self.session,
            self.identity,
            self.item,
            amount=bill.amount,
            state=bill.state,
            reserved=remaining,
        )


class JournalSettlement(Settlement):
    async def charge(self, bill: Receipt, remaining: Decimal) -> None:
        self.item.usd = bill.amount
        self.item.state = bill.state
        self.item.reserved = remaining

    def parameters(self) -> dict[str, Any]:
        return {"bill_" + k: getattr(self.item, k) for k in ("id", *SETTLE_FIELDS)}
