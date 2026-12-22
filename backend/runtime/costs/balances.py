"""Seed a budget period from individual calls or retained daily summaries."""

from abc import ABC, abstractmethod

import database as db
from sqlalchemy import func
from sqlmodel import select

from .models import CostCall, CostPeriod
from .pricing import NON_METERED, ZERO

SCOPES = {
    "account": None,
    "workspace": "owner",
    "provider": "provider",
    "connection": "connection_id",
    "model": "model",
    "alias": "alias",
    "token": "token_id",
}
INCOMPLETE = ("partial", "unknown")


class BalanceSource(ABC):
    async def load(self, session, budget, start, end):
        filters = {}
        if budget.scope not in ("account", "workspace"):
            filters[budget.scope] = budget.subject
        if budget.provider:
            filters["provider"] = budget.provider
        owners = db.owned_workspaces(budget.identity)
        if budget.owner:
            owners = owners.where(db.Workspace.id == budget.owner)
        if budget.scope == "workspace":
            owners = owners.where(db.Workspace.id == budget.subject)
        spent, reserved, unresolved = await self.amounts(
            session, owners, filters, start, end
        )
        return CostPeriod(
            budget_id=budget.id,
            start=start,
            spent=spent,
            reserved=reserved,
            unresolved=unresolved,
        )

    @abstractmethod
    async def amounts(self, session, owners, filters, start, end):
        """Return spend, outstanding reservations and unresolved call count."""


class CallBalance(BalanceSource):
    async def amounts(self, session, owners, filters, start, end):
        query = select(
            func.coalesce(func.sum(CostCall.usd), 0),
            func.coalesce(func.sum(CostCall.reserved), 0),
            func.count().filter(CostCall.state.in_(INCOMPLETE)),
        ).where(
            CostCall.owner.in_(owners),
            CostCall.created >= start,
            CostCall.created < end,
            CostCall.channel.not_in(NON_METERED),
        )
        for scope, value in filters.items():
            if scope == "alias":
                query = query.where(CostCall.alias_path.contains([value]))
            else:
                query = query.where(getattr(CostCall, SCOPES[scope]) == value)
        return (await session.exec(query)).one()


class RetainedBalance(BalanceSource):
    async def amounts(self, session, owners, filters, start, end):
        from . import totals

        rows = await totals.read(
            session,
            list(await session.exec(owners)),
            totals.CostFilters(channel="api", **filters),
            start,
            end,
        )
        return (
            sum((r["known"] for r in rows), ZERO),
            sum((r["reserved"] for r in rows), ZERO),
            sum(int(r["unresolved"]) for r in rows),
        )
