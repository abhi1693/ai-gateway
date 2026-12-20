"""Private cost rollups. A closed interval has exactly one source in each snapshot."""

import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal

import database as db
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from settings import Strict
from sqlalchemy import text

from . import budgets
from .pricing import ZERO, money, usd

DAY = 86400
HOUR = 3600
RAW_DAYS = 35
MISSING = "~unattributed"
Group = Literal[
    "workspace",
    "provider",
    "connection",
    "model",
    "alias",
    "token",
    "operation",
    "source",
    "role",
    "version",
    "channel",
    "state",
    "traffic",
    "offering",
    "canonical",
    "payer",
    "creator",
    "host",
]
Label = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[^\x00-\x1f]+$")]
Id = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class CostFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    period: Literal["today", "7d", "30d", "month", "custom"] = "month"
    start: int | None = Field(None, ge=0, le=10**11)
    end: int | None = Field(None, ge=0, le=10**11)
    group: Group = "provider"
    workspace_id: Label | None = None
    provider: Label | None = None
    connection: Label | None = None
    model: Label | None = None
    alias: Label | None = None
    token: Label | None = None
    operation: Label | None = None
    source: Label | None = None
    role: Label | None = None
    version: Label | None = None
    channel: Label | None = None
    state: Label | None = None
    traffic: Literal["all", "live", "evaluation"] = "all"
    offering: Label | None = None
    canonical: Label | None = None
    payer: Label | None = None
    creator: Label | None = None
    host: Label | None = None
    trace_id: Id | None = None
    job_id: Id | None = None
    chat_id: Label | None = None
    turn_id: Label | None = None

    def dates(self, now):
        today = now // DAY * DAY
        if self.period == "custom":
            if (
                self.start is None
                or self.end is None
                or self.start >= self.end
                or self.end - self.start > 400 * DAY
            ):
                raise HTTPException(422, "Choose a date range up to 400 days.")
            return self.start, self.end
        if self.period == "month":
            return budgets.interval("month", now)[0], now + 1
        n = {"today": 1, "7d": 7, "30d": 30}[self.period]
        return today - (n - 1) * DAY, now + 1

    def detail(self):
        return any((self.trace_id, self.job_id, self.chat_id, self.turn_id))


class CallFilters(CostFilters):
    page: int = Field(1, ge=1, le=1000000)
    sort: Literal["recent", "cost"] = "recent"


class Spend(Strict):
    calls: int
    metered: int
    priced: int
    unresolved: int
    pending: int
    local: int
    subscription: int
    api_tokens: int
    local_tokens: int
    subscription_tokens: int
    known: str
    reported: str
    estimated: str
    reserved: str
    evaluation: str
    savings: str | None
    internal: str | None
    internal_samples: int
    failed: str
    classifiers: str
    retries: str
    evaluators: str
    completed: int
    recovered: int
    rated: int
    accepted: int
    mean_ms: int | None
    per_completed: str | None
    per_accepted: str | None


class SpendingGroup(Strict):
    id: str
    name: str
    current: Spend
    previous: Spend | None


class DailySpend(Strict):
    start: int
    known: str
    reported: str
    estimated: str
    unresolved: int
    calls: int


class CostReport(Strict):
    as_of: int
    start: int
    end: int
    detail_since: int
    history_since: int
    incomplete: bool
    current: Spend
    previous: Spend | None
    groups: list[SpendingGroup]
    days: list[DailySpend]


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
DIM_NAMES = ", ".join(f'"{k}"' for k in DIMS)
NAMES = ", ".join(f'"{k}"' for k in METRICS)
SUMS = ", ".join(f'sum("{k}") AS "{k}"' for k in METRICS)
TYPES = ", ".join(
    [*(f'"{k}" text' for k in DIMS), *(f'"{k}" numeric' for k in METRICS)]
)
BY_DIM = ", ".join(str(i + 1) for i in range(len(DIMS)))


def where(f, params, *, raw=False):
    clauses = []
    for key, expr in DIMS.items():
        if key == "alias_path":
            continue
        value = getattr(f, key if key != "workspace" else "workspace_id")
        if value is None or key == "traffic" and value == "all":
            continue
        field = f"({expr})" if raw else f'"{key}"'
        if value == MISSING:
            clauses.append(field + " IS NULL")
        elif key == "alias":
            params["f_alias"] = value
            clauses.append(
                "CAST(alias_path AS jsonb) @> jsonb_build_array(CAST(:f_alias AS text))"
            )
        elif key == "state" and value == "unresolved":
            clauses.append(field + " IN ('partial','unknown')")
        else:
            params["f_" + key] = value
            clauses.append(field + "=:f_" + key)
    if raw:
        for key in EXACT:
            if value := getattr(f, key):
                params["f_" + key] = value
                clauses.append(key + "=:f_" + key)
    return " AND ".join(clauses) or "true"


async def read(s, owners, f, start, end):
    """Use materialized days, then residual hours, then raw gaps including invalidations."""
    if not owners or start >= end:
        return []
    params = {"owners": owners, "start": start, "end": end}
    label = f'"{f.group}"'
    raw_filter = where(f, params, raw=True)
    stored_filter = where(f, params)
    sql = f"""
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
          SELECT bucket-bucket%86400 AS day, {DIM_NAMES}, {NAMES} FROM covered b
          CROSS JOIN LATERAL jsonb_to_recordset(b.data) AS r({TYPES})
          WHERE {stored_filter}
          UNION ALL
          SELECT floor(created/86400)::bigint*86400 AS day,{DIM_SELECT},{METRIC_SELECT}
          FROM costcall c WHERE owner=ANY(:owners) AND created>=:start AND created<:end
             AND {raw_filter} AND NOT EXISTS (SELECT 1 FROM covered b WHERE c.owner=b.owner AND
                 b.bucket=floor(c.created/b.span)::bigint*b.span)
          GROUP BY {BY_DIM}, {len(DIMS) + 1}
        )
        SELECT day,{label} AS label,{SUMS} FROM pieces GROUP BY 1,2
    """
    if f.detail():
        sql = f"""SELECT floor(created/86400)::bigint*86400 AS day,({DIMS[f.group]}) AS label,
            {METRIC_SELECT} FROM costcall WHERE owner=ANY(:owners) AND created>=:start AND created<:end
            AND {raw_filter} GROUP BY 1,2"""
    return (await s.exec(text(sql), params=params)).mappings().all()


def spend(c, *, whole=True):
    result = {
        key: int(c[key])
        for key in (*COUNTS, "api_tokens", "subscription_tokens", "local_tokens")
        if key in Spend.model_fields
    }
    for key in (
        "known",
        "reported",
        "reserved",
        "evaluation",
        "classifiers",
        "evaluators",
        "retries",
        "failed",
    ):
        result[key] = money(c[key])
    result["estimated"] = money(c["known"] - c["reported"])
    result["internal"] = money(c["internal"]) if c["internal_samples"] else None
    result["savings"] = money(c["savings"]) if c["cache_samples"] else None
    complete = (
        whole and c["known"] >= 0 and c["priced"] == c["calls"] and c["completed"] > 0
    )
    result.update(
        mean_ms=round(c["duration"] / c["samples"]) if c["samples"] else None,
        per_completed=money(usd(c["known"] / c["completed"])) if complete else None,
        per_accepted=money(usd(c["known"] / c["accepted"]))
        if complete and c["accepted"] and c["rated"] == c["completed"]
        else None,
    )
    return Spend(**result)


def summarize(rows):
    by_day = defaultdict(Counter)
    groups = defaultdict(Counter)
    total = Counter()
    for row in rows:
        values = {k: row[k] or ZERO for k in METRICS}
        total.update(values)
        by_day[row["day"]].update(values)
        groups[row["label"] or MISSING].update(values)
    return total, by_day, groups


def calendar_floor(now):
    at = datetime.fromtimestamp(now, UTC)
    yr, month = divmod(at.year * 12 + at.month - 1 - 13, 12)
    return int(datetime(yr, month + 1, 1, tzinfo=UTC).timestamp())


def build(f, now, start, end, labels, current, previous, history, raw_since):
    total, days, groups = summarize(current)
    prev, _, prior = summarize(previous or [])
    incomplete = (
        start < history
        or end > now + DAY
        or (
            start < raw_since
            and (f.detail() or start % DAY != 0 or end < raw_since and end % DAY != 0)
        )
    )
    whole = not incomplete and not any(
        getattr(f, k)
        for k in (
            "connection",
            "model",
            "provider",
            "state",
            "channel",
            "role",
            "canonical",
            "offering",
            "operation",
            "creator",
            "host",
        )
    )
    rows = []
    for key in set(groups) | set(prior):
        name = "Unattributed" if key == MISSING else labels.get(key, key)
        full = whole and f.group in (
            "workspace",
            "alias",
            "source",
            "token",
            "traffic",
            "version",
            "payer",
        )
        rows.append(
            SpendingGroup(
                id=key,
                name=name,
                current=spend(groups[key], whole=full),
                previous=spend(prior[key], whole=full)
                if previous is not None
                else None,
            )
        )
    rows.sort(key=lambda g: (-Decimal(g.current.known), -g.current.calls, g.name, g.id))
    points = []
    for day in range(start // DAY * DAY, min(end, now + 1), DAY):
        n = days[day]
        points.append(
            DailySpend(
                start=day,
                known=money(n["known"]),
                reported=money(n["reported"]),
                estimated=money(n["known"] - n["reported"]),
                calls=int(n["calls"]),
                unresolved=int(n["unresolved"]),
            )
        )
    return CostReport(
        as_of=now,
        start=start,
        end=end,
        detail_since=raw_since,
        history_since=history,
        incomplete=incomplete,
        current=spend(total, whole=whole),
        previous=spend(prev, whole=whole) if previous is not None else None,
        groups=rows,
        days=points,
    )


async def owned(s, who, owner, f):
    if owner and (
        f.group == "workspace" or (f.workspace_id and f.workspace_id != owner)
    ):
        raise HTTPException(403, "Workspace scope required.")
    q = db.select(
        db.Workspace.id,
        db.Workspace.name,
        db.Workspace.connection_ids,
        db.Workspace.registered_at,
    ).where(db.Workspace.id.in_(db.owned_workspaces(who)))
    if key := owner or f.workspace_id:
        q = q.where(db.Workspace.id == key)
    rows = (await s.exec(q)).all()
    if not rows and key:
        raise HTTPException(404, "Workspace not found.")
    return rows


async def report(engine, who, owner, f, *, now=None):
    from async_work import compute

    now = int(now or time.time())
    start, end = f.dates(now)
    async with db.AsyncSession(engine) as s, s.begin():
        await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        rows = await owned(s, who, owner, f)
        owners = [r.id for r in rows]
        labels = {}
        if f.group == "workspace":
            labels = {r.id: r.name for r in rows}
        if f.group == "connection":
            labels = {v: k for r in rows for k, v in r.connection_ids.items()}
        if f.group == "token":
            labels = dict(
                (
                    await s.exec(
                        db.select(db.ApiToken.id, db.ApiToken.label).where(
                            db.ApiToken.owner.in_(owners)
                        )
                    )
                ).all()
            )
        if f.group == "provider":
            from providers import BUILTINS

            labels = {p.id: p.name for p in BUILTINS} | {"custom": "Custom endpoint"}
        if f.group in ("canonical", "offering"):
            lookup = (
                "SELECT id,canonical_id FROM catalogmodel"
                if f.group == "canonical"
                else "SELECT id,provider || ' / ' || upstream_id || ' · ' || channel FROM catalogoffering"
            )
            labels = dict(
                (
                    await s.exec(
                        text(
                            lookup
                            + " WHERE revision=(SELECT revision FROM catalogstate)"
                        )
                    )
                ).all()
            )
        if f.group == "role":
            labels = {
                "classifier": "Classifier",
                "answer": "First answer",
                "retry": "Retry",
                "evaluator": "Evaluator",
            }
        # Only retained traces were importable when this installation upgraded.
        first = await s.scalar(text("SELECT min(applied) FROM costhistory"))
        # No traffic was possible before registration. Only older workspaces
        # may have lost history to log expiry before the ledger was installed.
        history = calendar_floor(now)
        if first and any((r.registered_at or 0) < first - 30 * DAY for r in rows):
            history = max(history, first - 30 * DAY)
        raw_since = now // DAY * DAY - RAW_DAYS * DAY
        current = await read(s, owners, f, start, end)
        previous = None
        prior = start - (min(end, now + 1) - start)
        if (
            not f.detail()
            and prior >= history
            and (prior >= raw_since or not prior % DAY)
            and prior < start
        ):
            previous = await read(s, owners, f, prior, start)
    return await compute(
        build, f, now, start, end, labels, current, previous, history, raw_since
    )


async def refresh(engine, now=None, limit=128):
    now = int(now or time.time())
    async with db.AsyncSession(engine) as s, s.begin():
        await s.exec(
            text("""DELETE FROM costbucket WHERE
            (span=3600 AND bucket<:raw) OR (span=86400 AND bucket<:cutoff)"""),
            params={
                "raw": now // DAY * DAY - RAW_DAYS * DAY,
                "cutoff": calendar_floor(now),
            },
        )
        await s.exec(
            text("DELETE FROM costperiod WHERE start<:cutoff"),
            params={"cutoff": calendar_floor(now)},
        )
        await s.exec(
            text('DELETE FROM coststatement WHERE "end"<:cutoff'),
            params={"cutoff": calendar_floor(now)},
        )
        work = (
            await s.exec(
                text("""SELECT owner,span,bucket FROM costbucket WHERE data IS NULL
              AND bucket+span<=:at ORDER BY bucket,span DESC LIMIT :limit"""),
                params={"at": now, "limit": limit},
            )
        ).all()
    for owner, span, bucket in work:
        async with db.AsyncSession(engine) as s, s.begin():
            # Lock the marker before reading. An overlapping write invalidates it again.
            params = {
                "owner": owner,
                "span": span,
                "start": bucket,
                "end": bucket + span,
            }
            if not await s.scalar(
                text("""SELECT 1 FROM costbucket WHERE owner=:owner AND span=:span
                 AND bucket=:start AND data IS NULL FOR UPDATE SKIP LOCKED"""),
                params,
            ):
                continue
            await s.exec(
                text(f"""
                WITH rows AS (SELECT {DIM_SELECT},{METRIC_SELECT} FROM costcall
                 WHERE owner=:owner AND created>=:start AND created<:end GROUP BY {BY_DIM})
                UPDATE costbucket SET data=(SELECT coalesce(jsonb_agg(r),'[]'::jsonb) FROM rows r)
                WHERE owner=:owner AND span=:span AND bucket=:start AND NOT EXISTS (
                   SELECT 1 FROM rows WHERE pending>0)
            """),
                params=params,
            )
    async with db.AsyncSession(engine) as s, s.begin():
        # Keep whole raw days until their final summary is durable.
        await s.exec(
            text("""DELETE FROM costcall c WHERE c.created<:raw AND (
           c.created<:cutoff OR EXISTS(SELECT 1 FROM costbucket b WHERE b.owner=c.owner
             AND b.span=86400 AND b.bucket=floor(c.created/86400)::bigint*86400 AND b.data IS NOT NULL))"""),
            params={
                "raw": now // DAY * DAY - RAW_DAYS * DAY,
                "cutoff": calendar_floor(now),
            },
        )
    return len(work)
