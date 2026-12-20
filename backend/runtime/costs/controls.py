"""Browser-managed budgets with workspace-checked subjects and optimistic edits."""

import time
from typing import Annotated, Literal

import database as db
from fastapi import HTTPException
from model_facts import identity
from model_registry.choices import model_choices
from model_registry.resolve import service
from providers import BUILTINS
from pydantic import Field, model_validator
from settings import Strict
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from . import budgets
from .models import CostBudget, CostPeriod
from .pricing import decimal

USD = Annotated[str, Field(pattern=r"^(0|[1-9]\d{0,11})(\.\d{1,12})?$")]
Scope = Literal[
    "account", "workspace", "provider", "connection", "token", "route", "pool", "model"
]


class BudgetPolicy(Strict):
    scope: Scope
    subject: str = Field(default="", max_length=256)
    provider: str | None = Field(default=None, min_length=1, max_length=128)
    period: Literal["hour", "day", "month"]
    period_count: int = Field(default=1, ge=1, le=840, strict=True)
    mode: Literal["track", "enforce"]
    limit_usd: USD

    @model_validator(mode="after")
    def valid(self):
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


async def subjects(s, who, owner):
    choices = {"provider": {p.id: p.name for p in BUILTINS}, "model": {}}
    choices["provider"]["custom"] = "Custom endpoint"
    owners = db.owned_workspaces(who)
    if owner:
        owners = owners.where(db.Workspace.id == owner)
        row = (
            await s.exec(
                select(db.Workspace.connection_ids, db.Workspace.config).where(
                    db.Workspace.id.in_(owners)
                )
            )
        ).first()
        if not row:
            raise HTTPException(404, "Workspace not found.")
        choices.update(
            workspace={owner: "This workspace"},
            connection={v: k for k, v in row.connection_ids.items()},
            service={
                v: service(row.config, k, identity(row.config, k)[0])[0]
                for k, v in row.connection_ids.items()
                if k in row.config["accounts"] or k in row.config["providers"]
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
            route={k: k for k in row.config.get("routes", {})},
            pool={k: k for k in row.config.get("pools", {})},
        )
    else:
        choices["account"] = {"": "All workspaces"}
        choices["workspace"] = dict(
            (
                await s.exec(
                    select(db.Workspace.id, db.Workspace.name)
                    .where(db.Workspace.id.in_(owners))
                    .order_by(db.Workspace.name)
                )
            ).all()
        )
    return choices


async def get(engine, who, owner, *, include_models=False):
    async with db.AsyncSession(engine) as s, s.begin():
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


async def save(engine, who, owner, body=None, key=None, revision=None):
    try:
        async with db.AsyncSession(engine) as s, s.begin():
            # Match authorization's lock order. A new global cap must serialize
            # with workspace creation and the fast admission/settlement statements.
            await db.lock_account(s, who)
            q = db.owned_workspaces(who)
            if owner:
                q = q.where(db.Workspace.id == owner)
            if not (await s.exec(q.order_by(db.Workspace.id).with_for_update())).all():
                raise HTTPException(404, "Workspace not found.")
            await budgets.policy_lock(s, who, editing=True)
            now = int(time.time())
            if key:
                b = (
                    await s.exec(
                        budgets.managed(who, owner)
                        .where(CostBudget.id == key)
                        .with_for_update()
                    )
                ).first()
                if not b:
                    raise HTTPException(404, "Budget not found.")
                if b.revision != (body.revision if body else revision):
                    raise HTTPException(409, "Budget changed. Reload before editing.")
                if not body:
                    await s.delete(b)
                    return
                if (b.scope, b.subject, b.provider) != (
                    body.scope,
                    body.subject,
                    body.provider,
                ):
                    raise HTTPException(422, "Create a new budget for another target.")
                if (b.period, b.period_count) != (body.period, body.period_count):
                    # Period balances are derived data. Rebuild from immutable
                    # admissions, including outstanding holds, before releasing the lock.
                    await s.exec(delete(CostPeriod).where(CostPeriod.budget_id == b.id))
                    b.period, b.period_count = body.period, body.period_count
                b.revision += 1
            else:
                options = await subjects(s, who, owner)
                if (
                    body.scope not in options
                    or (body.provider and body.provider not in options["provider"])
                    or (
                        body.scope != "model"
                        and body.subject not in options[body.scope]
                    )
                ):
                    raise HTTPException(422, "Choose an available budget target.")
                if body.scope == "model":
                    entries = await model_choices(s, who, owner)
                    if not any(
                        body.subject in ids
                        for provider, ids in entries.items()
                        if body.provider is None or provider == body.provider
                    ):
                        raise HTTPException(
                            422,
                            "Choose an available model from the catalog for this provider.",
                        )
                b = CostBudget(
                    identity=who,
                    # Both screens manage the same workspace-owned row. The
                    # subject has been verified against the signed-in inventory.
                    owner=body.subject if body.scope == "workspace" else owner,
                    scope=body.scope,
                    subject=body.subject,
                    period=body.period,
                    period_count=body.period_count,
                    provider=body.provider,
                )
                s.add(b)
            b.mode = body.mode
            b.limit_usd = decimal(body.limit_usd)
            await s.flush()
            p = await budgets.balance(s, b, now)
            return BudgetStatus(**budgets.describe(b, p, now))
    except IntegrityError:
        raise HTTPException(
            409, "A budget already exists for this target and period."
        ) from None
