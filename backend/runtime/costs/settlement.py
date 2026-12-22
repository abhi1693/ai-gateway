"""Apply a provider receipt to a pending ledger entry."""

from abc import ABC, abstractmethod

from . import budgets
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


async def pending(session, key):
    item = await session.get(CostCall, key, with_for_update=True)
    return item if item and item.state == "pending" else None


class Settlement(ABC):
    def __init__(self, item: CostCall):
        self.item = item

    async def apply(self, bill: Receipt, usage, success):
        item = self.item
        # An incomplete receipt only releases the amount already accounted for.
        remaining = ZERO
        if bill.state in budgets.INCOMPLETE:
            remaining = max(ZERO, item.reserved - (bill.amount or ZERO))
        await self.charge(bill, remaining)
        item.details = {**item.details, **bill.details}
        item.tokens = usage.get("total_tokens")
        item.success = success
        item.savings = bill.savings

    def parameters(self):
        """Only journal-backed changes require additional SQL parameters."""
        return

    @abstractmethod
    async def charge(self, bill, remaining):
        """Record the charge and residual reservation together."""


class BudgetSettlement(Settlement):
    def __init__(self, item, session, identity):
        super().__init__(item)
        self.session = session
        self.identity = identity

    async def charge(self, bill, remaining):
        await budgets.change(
            self.session,
            self.identity,
            self.item,
            amount=bill.amount,
            state=bill.state,
            reserved=remaining,
        )


class JournalSettlement(Settlement):
    async def charge(self, bill, remaining):
        self.item.usd = bill.amount
        self.item.state = bill.state
        self.item.reserved = remaining

    def parameters(self):
        return {"bill_" + k: getattr(self.item, k) for k in ("id", *SETTLE_FIELDS)}
