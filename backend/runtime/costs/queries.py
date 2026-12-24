"""Bound cost filters and aggregation over raw calls and retained rollups."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import RowMapping, text
from sqlmodel.ext.asyncio.session import AsyncSession

if TYPE_CHECKING:
    from .totals import CostFilters


MISSING = "~unattributed"
DIMS = {
    "workspace": "owner",
    "alias_path": "CAST(alias_path AS text)",
    "connection": "connection_id",
    "token": "token_id",
    **{
        k: k
        for k in (
            "provider",
            "model",
            "alias",
            "operation",
            "source",
            "version",
            "channel",
            "state",
            "offering",
            "canonical",
            "payer",
        )
    },
    "creator": "details->>'creator'",
    "host": "details->>'host'",
    "role": "CASE WHEN role='answer' AND ordinal>0 THEN 'retry' ELSE role END",
    "traffic": "CASE WHEN benchmark THEN 'evaluation' ELSE 'live' END",
}
EXACT = ("trace_id", "job_id", "chat_id", "turn_id")
COUNTS = {
    "calls": "true",
    "metered": "channel='api'",
    "priced": "channel='api' AND state IN ('reported','estimated','free')",
    "pending": "state='pending'",
    "local": "channel='local'",
    "subscription": "channel='subscription'",
    "unresolved": "channel='api' AND state IN ('partial','unknown')",
    "completed": "outcome='completed'",
    "recovered": "outcome='completed' AND (ordinal>0 AND role='answer' OR details->>'recovered'='true')",
    "rated": "accepted IS NOT NULL AND outcome='completed'",
    "accepted": "accepted IS TRUE AND outcome='completed'",
    "samples": "outcome='completed' AND elapsed_ms IS NOT NULL",
    "cache_samples": "savings IS NOT NULL",
    "internal_samples": "channel='local' AND details->>'internal_usd' IS NOT NULL",
}
AMOUNTS = {
    "known": "usd",
    "reserved": "reserved",
    "savings": "savings",
    "internal": "CASE WHEN channel='local' THEN (details->>'internal_usd')::numeric END",
    "reported": """CASE WHEN state='reported' OR details->>'basis' IN ('OpenRouter credits','xAI usage','Provider evidence')
               THEN usd END""",
    "evaluation": "CASE WHEN benchmark THEN usd END",
    "classifiers": "CASE WHEN role='classifier' THEN usd END",
    "evaluators": "CASE WHEN role='evaluator' THEN usd END",
    "retries": "CASE WHEN role='answer' AND ordinal>0 THEN usd END",
    "failed": "CASE WHEN NOT success THEN usd END",
    "duration": "CASE WHEN outcome='completed' THEN elapsed_ms END",
    **{
        ch + "_tokens": f"CASE WHEN channel='{ch}' THEN tokens END"
        for ch in ("api", "local", "subscription")
    },
}
METRICS = {
    **{k: f"count(*) FILTER (WHERE {v})" for k, v in COUNTS.items()},
    **{k: f"coalesce(sum({v}),0)" for k, v in AMOUNTS.items()},
}
# All SQL identifiers/expressions below are module constants. Filter values are bound.
DIM_SELECT = ", ".join(f'{v} AS "{k}"' for k, v in DIMS.items())
METRIC_SELECT = ", ".join(f'{v} AS "{k}"' for k, v in METRICS.items())
NAMES = ", ".join(f'"{k}"' for k in METRICS)
SUMS = ", ".join(f'sum("{k}") AS "{k}"' for k in METRICS)
TYPES = ", ".join(
    [*(f'"{k}" text' for k in DIMS), *(f'"{k}" numeric' for k in METRICS)]
)
BY_DIM = ", ".join(str(i + 1) for i in range(len(DIMS)))


def _predicate(key: str, field: str, value: str, params: dict[str, Any]) -> str:
    if value == MISSING:
        return field + " IS NULL"
    if key == "state" and value == "unresolved":
        return field + " IN ('partial','unknown')"
    params["f_" + key] = value
    if key == "alias":
        return "CAST(alias_path AS jsonb) @> jsonb_build_array(CAST(:f_alias AS text))"
    return field + "=:f_" + key


def _exact_predicates(f: CostFilters, params: dict[str, Any]) -> list[str]:
    clauses = []
    for key in EXACT:
        if value := getattr(f, key):
            params["f_" + key] = value
            clauses.append(key + "=:f_" + key)
    return clauses


def where(f: CostFilters, params: dict[str, Any], *, raw: bool) -> str:
    clauses = []
    for key, expr in DIMS.items():
        if key == "alias_path":
            continue
        value = getattr(f, "workspace_id" if key == "workspace" else key)
        if value is None or (key == "traffic" and value == "all"):
            continue
        field = f"({expr})" if raw else f'"{key}"'
        clauses.append(_predicate(key, field, value, params))
    if raw:
        clauses.extend(_exact_predicates(f, params))
    return " AND ".join(clauses) or "true"


class ReportQuery(ABC):
    def __init__(
        self, filters: CostFilters, owners: list[str], start: int, end: int
    ) -> None:
        self.filters = filters
        self.params = {"owners": owners, "start": start, "end": end}

    async def execute(self, session: AsyncSession) -> Sequence[RowMapping]:
        sql = self.sql()
        connection = await session.connection()
        return (await connection.execute(text(sql), self.params)).mappings().all()

    def raw_calls(self, extra: str = "") -> str:
        # Filter before aggregation so only the requested dimension is grouped.
        return f"""
            SELECT floor(created/86400)::bigint*86400 AS day,
                   ({DIMS[self.filters.group]}) AS label, {METRIC_SELECT}
            FROM costcall c WHERE owner=ANY(:owners) AND created>=:start AND created<:end
            AND {where(self.filters, self.params, raw=True)} {extra}
            GROUP BY 1,2"""

    @abstractmethod
    def sql(self) -> str:
        """Return daily metrics by label for the requested owners and interval."""


class DetailQuery(ReportQuery):
    def sql(self) -> str:
        # Trace, job, chat and turn identifiers are absent from stored buckets.
        return self.raw_calls()


class RollupQuery(ReportQuery):
    def sql(self) -> str:
        """Prefer materialized days, then residual hours, then uncovered calls."""
        stored_filter = where(self.filters, self.params, raw=False)
        gaps = self.raw_calls("""AND NOT EXISTS (
            SELECT 1 FROM covered b WHERE c.owner=b.owner AND
                b.bucket=floor(c.created/b.span)::bigint*b.span)""")
        return f"""
        WITH days AS MATERIALIZED (
          SELECT owner, bucket, data FROM costbucket
          WHERE span=86400 AND owner=ANY(:owners) AND bucket>=:start AND bucket+86400<=:end
            AND data IS NOT NULL
        ), covered AS MATERIALIZED (
          SELECT owner,bucket,86400 AS span,data FROM days UNION ALL
          SELECT owner,bucket,3600,data FROM costbucket h
          WHERE span=3600 AND owner=ANY(:owners) AND bucket>=:start AND bucket+3600<=:end
            AND data IS NOT NULL AND NOT EXISTS (
              SELECT 1 FROM days d WHERE d.owner=h.owner AND d.bucket=h.bucket-h.bucket%86400)
        ), pieces AS (
          SELECT bucket-bucket%86400 AS day, r."{self.filters.group}" AS label, {NAMES}
          FROM covered b CROSS JOIN LATERAL jsonb_to_recordset(b.data) AS r({TYPES})
          WHERE {stored_filter}
          UNION ALL
          {gaps}
        )
        SELECT day,label,{SUMS} FROM pieces GROUP BY 1,2
        """
