"""Keep an organization's cost totals when one of its workspaces is deleted."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlalchemy import RowMapping, text
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

from .queries import BY_DIM, DIM_SELECT, METRIC_SELECT, SUMS, TYPES, where

if TYPE_CHECKING:
    from .totals import CostFilters

# Closed days already have a summary, which can outlive the raw calls. Days still
# open or invalidated are summarized from the calls that are about to be deleted.
RETAIN = f"""
INSERT INTO retainedcost(
    workspace_id, span, bucket, organization, workspace_name, deleted, data)
SELECT :owner, days.span, days.bucket, :organization, :name, :now, days.data FROM (
    SELECT b.span, b.bucket, coalesce(b.data, (
        SELECT jsonb_agg(r) FROM (
            SELECT {DIM_SELECT}, {METRIC_SELECT} FROM costcall
            WHERE owner = :owner AND created >= b.bucket
              AND created < b.bucket + b.span
            GROUP BY {BY_DIM}
        ) r
    )) AS data
    FROM costbucket b WHERE b.owner = :owner
) days
WHERE jsonb_array_length(days.data) > 0
"""


async def retain(session: AsyncSession, row: db.Workspace) -> None:
    """Call under the workspace lock, in the transaction that deletes it."""
    from .budgets import policy_lock

    if row.identity is None:
        raise ValueError("Only an owned workspace can retain account totals.")
    # A balance rebuild must observe either the live calls or their archive.
    await policy_lock(session, row.identity, editing=True)
    connection = await session.connection()
    await connection.execute(
        text(RETAIN),
        {
            "owner": row.id,
            "organization": row.identity,
            "name": row.name,
            "now": int(time.time()),
        },
    )


class Archive(NamedTuple):
    names: dict[str, str]
    partial: bool


async def coverage(
    session: AsyncSession, who: str, f: CostFilters, start: int, end: int
) -> Archive:
    """Deleted workspaces that may contribute to an account report."""
    connection = await session.connection()
    rows = await connection.execute(
        text("""
        SELECT workspace_id, workspace_name, min(bucket), max(bucket+span), deleted
        FROM retainedcost
        WHERE organization=:who AND span=86400 AND bucket<:end
          AND bucket+span>:start AND deleted>=:start
          AND workspace_id=coalesce(:workspace,workspace_id)
        GROUP BY workspace_id, workspace_name, deleted
        """),
        {"who": who, "workspace": f.workspace_id, "start": start, "end": end},
    )
    names = {}
    partial = False
    for key, name, first, last, deleted in rows:
        names[key] = name + " (deleted)"
        # We cannot split hours. A workspace deleted before the end of
        # the range has no later traffic to exclude from its last hour.
        if (first < start and start % 3600) or (
            end < last and end <= deleted and end % 3600
        ):
            partial = True
    return Archive(names, partial)


async def read(
    session: AsyncSession, who: str, f: CostFilters, start: int, end: int
) -> Sequence[RowMapping]:
    """Select complete days and only use hours for the uncovered edges.

    A bucket is closed at deletion even if its UTC day hasn't finished.
    Raw request identifiers are never kept in these summaries.
    """
    if f.detail():
        return []
    params: dict[str, Any] = {"who": who, "start": start, "end": end}
    predicate = where(f, params, raw=False)
    connection = await session.connection()
    result = await connection.execute(
        text(f"""
        WITH covered AS (
            SELECT bucket, data FROM retainedcost
            WHERE organization=:who AND bucket>=:start AND bucket<:end
              AND (bucket+span<=:end OR deleted<:end)
              AND (span=86400 OR bucket-bucket%86400<:start
                   OR (bucket-bucket%86400+86400>:end AND deleted>=:end))
        )
        SELECT bucket-bucket%86400 AS day, r."{f.group}" AS label, {SUMS}
        FROM covered CROSS JOIN LATERAL jsonb_to_recordset(data) AS r({TYPES})
        WHERE {predicate}
        GROUP BY 1,2
        """),
        params,
    )
    return result.mappings().all()
