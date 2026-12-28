"""Browser-managed budgets with workspace-checked subjects and optimistic edits."""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Annotated, Literal, Self, overload

from config.settings import Strict
from fastapi import HTTPException
from model_registry.choices import model_choices
from providers import BUILTINS
from providers.registry import connection_target
from pydantic import Field, model_validator
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import audit
from storage import database as db

from . import budgets
from .models import CostBudget, CostPeriod
from .pricing import decimal

USD = Annotated[str, Field(pattern=r"^(0|[1-9]\d{0,11})(\.\d{1,12})?$")]
Scope = Literal[
    "account", "workspace", "provider", "connection", "token", "alias", "model"
]


class BudgetPolicy(Strict):
    scope: Scope
    subject: str = Field(default="", max_length=256)
    provider: str | None = Field(default=None, min_length=1, max_length=128)
    period: Literal["hour", "day", "month"]
    period_count: int = Field(default=1, ge=1, le=840, strict=True)
    mode: Literal["track", "enforce"]
    token_counting: Literal["estimated", "accurate", "adaptive"] = "estimated"
    safety_margin_pct: int = Field(default=10, ge=0, le=100, strict=True)
    limit_usd: USD

    @model_validator(mode="after")
    def valid(self) -> Self:
        if not decimal(self.limit_usd) or not self.subject.isprintable():
            raise ValueError("Enter a positive USD limit and a valid budget target.")
        if self.provider is not None and self.scope != "model":
            raise ValueError("A provider filter applies only to model budgets.")
        # Only daily aggregates survive beyond the 35-day detail window.
        if self.period_count > {"hour": 840, "day": 365, "month": 12}[self.period]:
            raise ValueError("Use up to 840 hours, 365 days or 12 months.")
        return self


class BudgetEdit(BudgetPolicy):
    revision: int = Field(ge=1)


class BudgetStatus(BudgetEdit):
    id: str
    start: int
    reset: int
    spent: str
    reserved: str
    available: str
    unresolved: int


class CostControls(Strict):
    budgets: list[BudgetStatus]
    subjects: dict[str, dict[str, str]]
    models_by_provider: dict[str, list[str]] = Field(default_factory=dict)


async def subjects(
    s: AsyncSession, who: str, owner: str | None
) -> dict[str, dict[str, str]]:
    choices = {"provider": {p.id: p.name for p in BUILTINS}, "model": {}}
    choices["provider"]["custom"] = "Custom endpoint"
    owners = db.owned_workspaces(who)
    if owner:
        owners = owners.where(db.Workspace.id == owner)
        row = (
            await s.exec(
                select(db.Workspace.connection_ids, db.Workspace.config).where(
                    col(db.Workspace.id).in_(owners)
                )
            )
        ).first()
        if not row:
            raise HTTPException(404, "Workspace not found.")
        connection_ids, config = row
        choices.update(
            workspace={owner: "This workspace"},
            connection={v: k for k, v in connection_ids.items()},
            service={
                v: connection_target(config, k).service
                for k, v in connection_ids.items()
                if k in config["accounts"] or k in config["providers"]
            },
            token=dict(
                (
                    await s.exec(
                        select(db.ApiToken.id, db.ApiToken.label).where(
                            db.ApiToken.owner == owner
                        )
                    )
                ).all()
            ),
            alias={k: k for k in config.get("aliases", {})},
        )
    else:
        choices["account"] = {"": "All workspaces"}
        choices["workspace"] = dict(
            (
                await s.exec(
                    select(db.Workspace.id, db.Workspace.name)
                    .where(col(db.Workspace.id).in_(owners))
                    .order_by(db.Workspace.name)
                )
            ).all()
        )
    return choices


async def get(
    engine: AsyncEngine, who: str, owner: str | None, *, include_models: bool = False
) -> CostControls:
    async with AsyncSession(engine) as s, s.begin():
        await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        now = int(time.time())
        options = await subjects(s, who, owner)
        models = await model_choices(s, who, owner) if include_models else {}
        if models:
            options["model"] = {
                k: k for k in sorted({m for names in models.values() for m in names})
            }
        active = await budgets.current(s, who, owner, now, visible=True)
        return CostControls(
            budgets=[BudgetStatus(**budgets.describe(b, p, now)) for b, p in active],
            subjects=options,
            models_by_provider=models,
        )


async def _lock_scope(s: AsyncSession, who: str, owner: str | None) -> None:
    # Match admission's lock order, including concurrent workspace creation.
    await db.lock_account(s, who)
    q = db.owned_workspaces(who)
    if owner:
        q = q.where(db.Workspace.id == owner)
    if not (await s.exec(q.order_by(db.Workspace.id).with_for_update())).all():
        raise HTTPException(404, "Workspace not found.")
    await budgets.policy_lock(s, who, editing=True)


async def _existing(
    s: AsyncSession, who: str, owner: str | None, key: str, revision: int | None
) -> CostBudget:
    query = budgets.managed(who, owner).where(CostBudget.id == key).with_for_update()
    budget = (await s.exec(query)).first()
    if not budget:
        raise HTTPException(404, "Budget not found.")
    if budget.revision != revision:
        raise HTTPException(409, "Budget changed. Reload before editing.")
    return budget


async def _validate_target(
    s: AsyncSession, who: str, owner: str | None, body: BudgetPolicy
) -> None:
    options = await subjects(s, who, owner)
    if body.scope != "model":
        if body.subject not in options.get(body.scope, {}):
            raise HTTPException(422, "Choose an available budget target.")
        return
    if body.provider is not None and body.provider not in options["provider"]:
        raise HTTPException(422, "Choose an available budget target.")
    entries = await model_choices(s, who, owner)
    if not any(
        body.subject in ids
        for provider, ids in entries.items()
        if body.provider is None or provider == body.provider
    ):
        raise HTTPException(
            422, "Choose an available model from the catalog for this provider."
        )


async def _edit(s: AsyncSession, budget: CostBudget, body: BudgetPolicy) -> None:
    if (budget.scope, budget.subject, budget.provider) != (
        body.scope,
        body.subject,
        body.provider,
    ):
        raise HTTPException(422, "Create a new budget for another target.")
    if (budget.period, budget.period_count) != (body.period, body.period_count):
        # Rebuild derived balances, including holds, before releasing the lock.
        await s.exec(delete(CostPeriod).where(col(CostPeriod.budget_id) == budget.id))
    budget.revision += 1


def _target_label(budget: CostBudget) -> str:
    # Workspace identity is already carried separately on the event.
    if budget.scope in ("account", "workspace"):
        return budget.scope.title()
    parts = (budget.scope.title(), budget.provider, budget.subject)
    return " · ".join(p for p in parts if p)


def _description(budget: CostBudget) -> str:
    amount = format(budget.limit_usd.normalize(), "f")
    unit = budget.period + ("s" if budget.period_count != 1 else "")
    return (
        f"{budget.mode} ${amount} every {budget.period_count} {unit}"
        f" · {budget.token_counting} · {budget.safety_margin_pct}% margin"
    )


def _record_change(
    s: AsyncSession,
    member: db.Membership | None,
    budget: CostBudget,
    action: audit.Action,
    previous: str | None,
) -> None:
    if member:
        audit.record(
            s,
            member,
            action,
            budget.id,
            _target_label(budget),
            workspace_id=budget.owner,
            before=previous,
            after=None if action == "budget_deleted" else _description(budget),
        )


def _counting(budget: CostBudget, body: BudgetPolicy, *, creating: bool) -> None:
    # An edit that only changes the limit keeps the current counting policy.
    if creating or "token_counting" in body.model_fields_set:
        budget.token_counting = body.token_counting
    if creating or "safety_margin_pct" in body.model_fields_set:
        budget.safety_margin_pct = body.safety_margin_pct


@overload
async def save(
    engine: AsyncEngine,
    who: str,
    owner: str | None,
    body: BudgetPolicy,
    *,
    actor: str | None = None,
) -> BudgetStatus: ...
@overload
async def save(
    engine: AsyncEngine,
    who: str,
    owner: str | None,
    body: BudgetEdit,
    key: str,
    *,
    actor: str | None = None,
) -> BudgetStatus: ...
@overload
async def save(
    engine: AsyncEngine,
    who: str,
    owner: str | None,
    *,
    key: str,
    revision: int,
    actor: str | None = None,
) -> None: ...
async def save(
    engine: AsyncEngine,
    who: str,
    owner: str | None,
    body: BudgetPolicy | None = None,
    key: str | None = None,
    revision: int | None = None,
    *,
    actor: str | None = None,
) -> BudgetStatus | None:
    try:
        async with AsyncSession(engine) as s, s.begin():
            await _lock_scope(s, who, owner)
            member = await audit.writer(s, who, actor, budget=True) if actor else None
            previous = None
            now = int(time.time())
            if key:
                budget = await _existing(
                    s,
                    who,
                    owner,
                    key,
                    body.revision if isinstance(body, BudgetEdit) else revision,
                )
                previous = _description(budget)
                if body is None:
                    _record_change(s, member, budget, "budget_deleted", previous)
                    await s.delete(budget)
                    return None
                await _edit(s, budget, body)
                budget.period = body.period
                budget.mode = body.mode
                budget.limit_usd = Decimal(body.limit_usd)
            else:
                if body is None:
                    raise HTTPException(422, "Provide a budget policy.")
                await _validate_target(s, who, owner, body)
                # Both screens manage the same workspace-owned row.
                budget = CostBudget(
                    identity=who,
                    period=body.period,
                    mode=body.mode,
                    limit_usd=Decimal(body.limit_usd),
                    owner=body.subject if body.scope == "workspace" else owner,
                    scope=body.scope,
                    subject=body.subject,
                    provider=body.provider,
                )
                s.add(budget)
            budget.period_count = body.period_count
            _counting(budget, body, creating=not key)
            _record_change(
                s,
                member,
                budget,
                "budget_updated" if key else "budget_created",
                previous,
            )
            await s.flush()
            period = await budgets.balance(s, budget, now)
            return BudgetStatus(**budgets.describe(budget, period, now))
    except IntegrityError:
        raise HTTPException(
            409, "A budget already exists for this target and period."
        ) from None
