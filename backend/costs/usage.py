"""Workspace analysis of retained provider receipts, without request content."""

import time
from typing import Any, Literal

from config.settings import Strict
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession

from .totals import DAY, CostFilters, Label, owned

Axis = Literal[
    "model", "provider", "token", "project", "operation", "alias", "source", "period"
]


class UsageFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    period: Literal["1h", "24h", "7d", "30d"] = "30d"
    mode: Literal["live", "evaluation"] = "live"
    rows: Axis = "model"
    columns: Axis | None = None
    interval: Literal["day", "week", "month"] = "day"
    model: Label | None = None
    provider: Label | None = None
    token: Label | None = None
    project: Label | None = None
    operation: Label | None = None
    alias: Label | None = None
    source: Label | None = None
    chat_id: Label | None = None
    page: int = Field(default=1, ge=1, le=1000000)


class UsageCell(Strict):
    label: str | None
    column: str | None
    requests: int
    calls: int
    tokens: int | None
    missing_tokens: int
    input_tokens: int | None
    output_tokens: int | None
    cached: int | None
    hits: int
    cost: str | None
    unpriced: int
    saved: str | None
    latest: float | None


class ActiveSpend(Strict):
    month: str
    active: int
    priced: int
    median: float | None
    p90: float | None


class UsageReport(Strict):
    start: int
    as_of: int
    choices: dict[str, list[str]]
    token_names: dict[str, str]
    total: UsageCell
    models: list[UsageCell]
    projects: list[UsageCell]
    cells: list[UsageCell]
    truncated: bool
    users: list[ActiveSpend]
    chats: list[UsageCell]
    recent: list[UsageCell]
    more: bool


FIELDS = ("model", "provider", "token", "project", "operation", "alias", "source")
AXES = {**{k: k for k in FIELDS}, "period": "bucket"}
LIMIT = 1000
PAGE = 25
BASE = """
WITH receipts AS (
 SELECT c.model,c.provider,c.operation,c.alias,c.source,c.token_id AS token,
        t.project,t.label AS token_name,c.chat_id,h.author,c.created,c.trace_id,
        to_char(date_trunc(:interval,timezone('UTC',to_timestamp(c.created))), 'YYYY-MM-DD') AS bucket,
        c.tokens,c.usd,c.savings,
        c.channel='api' AND (c.usd IS NULL OR c.state IN ('partial','unknown','pending')) AS unpriced,
        (c.details->'units'->>'input')::bigint AS inputs,
        (c.details->'units'->>'output')::bigint AS outputs,
        (c.details->'units'->>'cache_read')::bigint AS cached
 FROM costcall c
 LEFT JOIN apitoken t ON t.owner=c.owner AND t.id=c.token_id
 LEFT JOIN playgroundchat h ON h.owner=c.owner AND h.id=c.chat_id
 WHERE c.owner=:owner AND c.created>=:start AND c.created<:end AND c.benchmark=:evaluation
)
"""
STATS = """
 count(DISTINCT trace_id) AS requests, count(*) AS calls,
 sum(tokens)::bigint AS tokens, count(*)-count(tokens) AS missing_tokens,
 sum(inputs)::bigint AS input_tokens,sum(outputs)::bigint AS output_tokens,
 sum(cached)::bigint AS cached, count(*) FILTER(WHERE cached>0) AS hits,
 sum(usd)::text AS cost,count(*) FILTER(WHERE unpriced) AS unpriced,
 sum(savings)::text AS saved,max(created) AS latest
"""
# Only complete user totals enter percentiles. Never return author identifiers.
USERS = """
 SELECT month,count(*) AS active,count(spend) AS priced,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY spend) AS median,
        percentile_cont(0.9) WITHIN GROUP (ORDER BY spend) AS p90
 FROM (
   SELECT to_char(timezone('UTC',to_timestamp(created)),'YYYY-MM') AS month,
          CASE WHEN NOT bool_or(unpriced) THEN sum(usd) END AS spend
   FROM selected WHERE author IS NOT NULL GROUP BY 1,author
 ) AS people GROUP BY month ORDER BY month
"""


def breakdown(f: UsageFilters) -> str:
    # Only static expressions from the allowlist are interpolated.
    row = AXES[f.rows]
    column = AXES[f.columns] if f.columns and f.columns != f.rows else "NULL::text"
    parts = [
        f"SELECT 'total' AS section,NULL::text AS label,NULL::text AS column,{STATS} FROM selected"
    ]
    for section, first, second, order, limit in (
        ("cells", row, column, "2,3", str(LIMIT + 1)),
        ("models", "model", "NULL::text", "2", str(LIMIT + 1)),
        ("projects", "project", "NULL::text", "2", str(LIMIT + 1)),
        ("chats", "chat_id", "NULL::text", "latest DESC,2", "20"),
        (
            "recent",
            "trace_id",
            "string_agg(DISTINCT model, ', ' ORDER BY model)",
            "latest DESC,2",
            "26 OFFSET :offset",
        ),
    ):
        where = "WHERE chat_id IS NOT NULL" if section == "chats" else ""
        grouping = "2" if section == "recent" else "2,3"
        parts.append(f"""(SELECT '{section}',{first},{second},{STATS} FROM selected
          {where} GROUP BY {grouping} ORDER BY {order} LIMIT {limit})""")
    return " UNION ALL ".join(parts)


async def report(
    engine: AsyncEngine,
    who: str,
    owner: str,
    f: UsageFilters,
    *,
    now: int | None = None,
) -> UsageReport:
    now = int(time.time()) if now is None else now
    start = now - {"1h": 3600, "24h": DAY, "7d": 7 * DAY, "30d": 30 * DAY}[f.period]
    params: dict[str, Any] = {
        "owner": owner,
        "start": start,
        "end": now + 1,
        "evaluation": f.mode == "evaluation",
        "interval": f.interval,
        "offset": (f.page - 1) * PAGE,
    }
    filters = []
    for field in (*FIELDS, "chat_id"):
        if value := getattr(f, field):
            filters.append(f"{field}=:{field}")
            params[field] = value
    selected = (
        BASE
        + ", selected AS (SELECT * FROM receipts WHERE "
        + (" AND ".join(filters) or "true")
        + ") "
    )
    choices = ", ".join(
        f"(array_agg(DISTINCT {k} ORDER BY {k}) FILTER(WHERE {k} IS NOT NULL))[1:1000] AS {k}"
        for k in FIELDS
    )
    groups: dict[str, list[UsageCell]] = {
        k: [] for k in ("total", "models", "projects", "cells", "chats", "recent")
    }
    async with AsyncSession(engine) as s, s.begin():
        conn = await s.connection(
            execution_options={"isolation_level": "REPEATABLE READ"}
        )
        await owned(s, who, owner, CostFilters())
        options = (
            (
                await conn.execute(
                    text(
                        BASE
                        + " SELECT "
                        + choices
                        + ", jsonb_object_agg(DISTINCT token,token_name) FILTER(WHERE token_name IS NOT NULL) AS names FROM receipts"
                    ),
                    params,
                )
            )
            .mappings()
            .one()
        )
        for record in (
            await conn.execute(text(selected + breakdown(f)), params)
        ).mappings():
            values = dict(record)
            groups[values.pop("section")].append(UsageCell.model_validate(values))
        users = [
            ActiveSpend.model_validate(dict(r))
            for r in (await conn.execute(text(selected + USERS), params)).mappings()
        ]
    return UsageReport(
        start=start,
        as_of=now,
        choices={k: options[k] or [] for k in FIELDS},
        token_names=options["names"] or {},
        total=groups["total"][0],
        models=groups["models"][:LIMIT],
        projects=groups["projects"][:LIMIT],
        cells=groups["cells"][:LIMIT],
        truncated=any(len(v) > LIMIT for v in groups.values()),
        users=users,
        chats=groups["chats"],
        recent=groups["recent"][:PAGE],
        more=len(groups["recent"]) > PAGE,
    )
