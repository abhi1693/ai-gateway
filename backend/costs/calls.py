"""Bounded drill-downs. Neither prompts nor provider secrets are exportable here."""

from __future__ import annotations

import csv
import io
import time
from collections.abc import Sequence
from typing import Literal, overload

from concurrency.async_work import compute
from config.settings import Strict
from fastapi import HTTPException, Response
from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession

from . import retention, totals
from .pricing import money
from .queries import where

PAGE = 25
MAX_CSV = 25000


class BillLine(Strict):
    item: str
    quantity: str
    unit: str
    rate: str
    source: str
    checked: int | None = None
    usd: str


class CallCost(Strict):
    id: str
    owner: str
    trace_id: str
    ordinal: int
    role: str
    created: float
    token_id: str
    provider: str | None
    connection_id: str | None
    connection: str | None
    channel: str
    model: str
    canonical: str | None
    offering: str | None
    operation: str
    alias: str | None
    alias_path: list[str]
    version: str | None
    source: str
    benchmark: bool
    chat_id: str | None
    turn_id: str | None
    job_id: str | None
    payer: str
    state: str
    usd: str | None
    reserved: str
    savings: str | None
    success: bool | None
    tokens: int | None
    outcome: str | None
    accepted: bool | None
    elapsed_ms: int | None
    revision: int
    quote: str | None
    reason: str | None
    basis: str | None
    reference: str | None
    catalog: str | None
    internal_usd: str | None
    creator: str | None
    host: str | None
    reported_model: str | None
    lines: list[BillLine]


class CostCalls(Strict):
    items: list[CallCost]
    more: bool
    incomplete: bool


def values(row: RowMapping) -> CallCost:
    raw = dict(row)
    details = raw.pop("details")
    for key in ("usd", "reserved", "savings"):
        raw[key] = money(raw[key])
    return CallCost(
        **raw,
        lines=details.get("lines", []),
        **{
            key: details.get(key)
            for key in (
                "quote",
                "basis",
                "reason",
                "reference",
                "reported_model",
                "creator",
                "host",
                "catalog",
                "internal_usd",
            )
        },
    )


def safe(value: object) -> object:
    if isinstance(value, str) and (
        value.lstrip().startswith(("=", "-", "+", "@"))
        or value.startswith(("\t", "\r", "\n"))
    ):
        return "'" + value
    return value


def export(rows: Sequence[RowMapping]) -> Response:
    result = io.StringIO(newline="")
    columns = [k for k in CallCost.model_fields if k != "lines"]
    writer = csv.writer(result)
    writer.writerow(columns)
    for row in rows:
        item = values(row)
        writer.writerow([safe(getattr(item, k)) for k in columns])
    return Response(
        result.getvalue(),
        media_type="text/csv",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="gateway-costs.csv"',
        },
    )


@overload
async def list_calls(
    engine: AsyncEngine,
    who: str,
    owner: str | None,
    f: totals.CallFilters,
    *,
    download: Literal[False] = False,
) -> CostCalls: ...
@overload
async def list_calls(
    engine: AsyncEngine,
    who: str,
    owner: str | None,
    f: totals.CostFilters,
    *,
    download: Literal[True],
) -> Response: ...
async def list_calls(
    engine: AsyncEngine,
    who: str,
    owner: str | None,
    f: totals.CostFilters,
    *,
    download: bool = False,
) -> CostCalls | Response:
    page = f.page if isinstance(f, totals.CallFilters) else 1
    by_cost = isinstance(f, totals.CallFilters) and f.sort == "cost"
    now = int(time.time())
    start, end = f.dates(now)
    since = now // totals.DAY * totals.DAY - totals.RAW_DAYS * totals.DAY
    if download and start < since:
        raise HTTPException(
            422, "Export a range within the last 35 days of individual calls."
        )
    async with AsyncSession(engine) as s, s.begin():
        connection = await s.connection(
            execution_options={"isolation_level": "REPEATABLE READ"}
        )
        owners, selected_archive = await totals.owned(s, who, owner, f)
        if download and selected_archive:
            raise HTTPException(
                422, "Individual calls are unavailable for a deleted workspace."
            )
        archived = (
            not owner
            and not download
            and bool((await retention.coverage(s, who, f, start, end)).names)
        )
        limit = MAX_CSV if download else PAGE
        params = {
            "owners": [x.id for x in owners],
            "start": start,
            "end": end,
            "limit": limit + 1,
            "offset": 0 if download else (page - 1) * PAGE,
        }
        filters = where(f, params, raw=True)
        sort = "usd DESC NULLS LAST," if not download and by_cost else ""
        sql = f"""SELECT * FROM costcall WHERE owner=ANY(:owners) AND created>=:start
               AND created<:end AND {filters} ORDER BY {sort}created DESC,id LIMIT :limit OFFSET :offset"""
        rows = (await connection.execute(text(sql), params)).mappings().all()
    if download:
        if len(rows) > limit:
            raise HTTPException(
                422, "Narrow your filters to export up to 25,000 calls."
            )
        return await compute(export, rows)
    return CostCalls(
        items=[values(row) for row in rows[:limit]],
        more=len(rows) > limit,
        incomplete=start < since or archived,
    )
