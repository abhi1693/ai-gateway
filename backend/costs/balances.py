"""Seed a budget period from individual calls or retained daily summaries."""

from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal

from sqlalchemy import func
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar
from storage import database as db

from .models import CostBudget, CostCall, CostPeriod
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
    async def load(
        self, session: AsyncSession, budget: CostBudget, start: int, end: int
    ) -> CostPeriod:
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
        if budget.owner is None:
            from . import retention, totals

            rows = await retention.read(
                session,
                budget.identity,
                totals.CostFilters.model_validate({**filters, "channel": "api"}),
                start,
                end,
            )
            spent += sum((row["known"] for row in rows), ZERO)
            reserved += sum((row["reserved"] for row in rows), ZERO)
            unresolved += sum(int(row["unresolved"]) for row in rows)
        return CostPeriod(
            budget_id=budget.id,
            start=start,
            spent=spent,
            reserved=reserved,
            unresolved=unresolved,
        )

    @abstractmethod
    async def amounts(
        self,
        session: AsyncSession,
        owners: SelectOfScalar[str],
        filters: dict[str, str],
        start: int,
        end: int,
    ) -> tuple[Decimal, Decimal, int]:
        """Return spend, outstanding reservations and unresolved call count."""


class CallBalance(BalanceSource):
    async def amounts(
        self,
        session: AsyncSession,
        owners: SelectOfScalar[str],
        filters: dict[str, str],
        start: int,
        end: int,
    ) -> tuple[Decimal, Decimal, int]:
        query = select(
            func.coalesce(func.sum(CostCall.usd), 0),
            func.coalesce(func.sum(CostCall.reserved), 0),
            func.count().filter(col(CostCall.state).in_(INCOMPLETE)),
        ).where(
            col(CostCall.owner).in_(owners),
            CostCall.created >= start,
            CostCall.created < end,
            col(CostCall.channel).not_in(NON_METERED),
        )
        for scope, value in filters.items():
            if scope == "alias":
                query = query.where(col(CostCall.alias_path).contains([value]))
            else:
                field = SCOPES[scope]
                if field is None:
                    raise ValueError("Account scope cannot be a column filter")
                query = query.where(getattr(CostCall, field) == value)
        return (await session.exec(query)).one()


class RetainedBalance(BalanceSource):
    async def amounts(
        self,
        session: AsyncSession,
        owners: SelectOfScalar[str],
        filters: dict[str, str],
        start: int,
        end: int,
    ) -> tuple[Decimal, Decimal, int]:
        from . import totals

        rows = await totals.read(
            session,
            list(await session.exec(owners)),
            totals.CostFilters.model_validate({**filters, "channel": "api"}),
            start,
            end,
        )
        return (
            sum((r["known"] for r in rows), ZERO),
            sum((r["reserved"] for r in rows), ZERO),
            sum(int(r["unresolved"]) for r in rows),
        )
