"""Ledger tables. Names are snapshots, authorization always uses opaque IDs."""

import secrets
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Column, Float, Numeric
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

WORKSPACE_FK = "workspace.id"


def identifier() -> str:
    return secrets.token_hex(16)


def amount(*, nullable: bool = False) -> Column[Decimal]:
    return Column(Numeric(34, 12), nullable=nullable)


class CostCall(SQLModel, table=True):
    id: str = Field(default_factory=identifier, primary_key=True)
    owner: str = Field(foreign_key=WORKSPACE_FK, ondelete="CASCADE")
    trace_id: str
    ordinal: int
    role: str
    created: float = Field(sa_column=Column(Float, nullable=False))
    token_id: str
    provider: str | None = None
    connection_id: str | None = None
    connection: str | None = None
    channel: str
    model: str
    canonical: str | None = None
    offering: str | None = None
    operation: str
    alias: str | None = None
    alias_path: list[str] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False)
    )
    version: str | None = None
    source: str
    benchmark: bool = False
    chat_id: str | None = None
    turn_id: str | None = None
    job_id: str | None = None
    payer: str = "workspace"
    state: str = "pending"
    usd: Decimal | None = Field(default=None, sa_column=amount(nullable=True))
    reserved: Decimal = Field(default=Decimal(0), sa_column=amount())
    savings: Decimal | None = Field(default=None, sa_column=amount(nullable=True))
    success: bool | None = None
    tokens: int | None = Field(default=None, sa_column=Column(BigInteger))
    # Request-level counters live on exactly one (last dispatched) call.
    outcome: str | None = None
    accepted: bool | None = None
    elapsed_ms: int | None = None
    details: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    revision: int = 1


class CostBudget(SQLModel, table=True):
    id: str = Field(default_factory=identifier, primary_key=True)
    identity: str
    owner: str | None = Field(
        default=None, foreign_key=WORKSPACE_FK, ondelete="CASCADE"
    )
    scope: str
    subject: str
    provider: str | None = None
    period: str
    period_count: int = 1
    mode: str
    token_counting: str = "estimated"
    safety_margin_pct: int = 10
    limit_usd: Decimal = Field(sa_column=amount())
    revision: int = 1


class CostPeriod(SQLModel, table=True):
    budget_id: str = Field(
        primary_key=True, foreign_key="costbudget.id", ondelete="CASCADE"
    )
    start: int = Field(primary_key=True)
    spent: Decimal = Field(sa_column=amount())
    reserved: Decimal = Field(sa_column=amount())
    unresolved: int


class CostAdjustment(SQLModel, table=True):
    call_id: str = Field(
        primary_key=True, foreign_key="costcall.id", ondelete="CASCADE"
    )
    revision: int = Field(primary_key=True)
    created: int
    actor: str
    reason: str
    previous: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    updated: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))


class CostStatement(SQLModel, table=True):
    id: str = Field(default_factory=identifier, primary_key=True)
    owner: str = Field(foreign_key=WORKSPACE_FK, ondelete="CASCADE")
    provider: str
    connection_id: str | None = None
    start: int
    end: int
    usd: Decimal = Field(sa_column=amount())
    created: int
