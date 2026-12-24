"""Validate and publish the installation's first-party model catalog."""

import argparse
import asyncio
import json
import time
from pathlib import Path

from concurrency.async_work import file_io
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from storage import database as db

from . import store
from .measurements import summed_counters, upper_bound
from .review import preview
from .sources import CatalogSettings


async def history(engine: AsyncEngine) -> list[dict[str, object]]:
    async with engine.connect() as conn:
        result = await conn.execute(text("""
            SELECT r.id,r.published,r.model_count,r.offering_count,
                   s.revision=r.id AS active,s.pinned AND s.revision=r.id AS pinned,
                   CASE WHEN s.revision=r.id THEN s.checked END AS checked,
                   CASE WHEN s.revision=r.id THEN s.failed END AS failed
            FROM catalogrevision r CROSS JOIN catalogstate s
            ORDER BY r.published DESC,r.id
        """))
        return [dict(row) for row in result.mappings()]


GROUPS = {
    "provider": "v.provider",
    "model": "v.model_id, m.canonical_id",
    "offering": "v.provider, v.model_id, m.canonical_id, v.offering, o.channel, o.upstream_id",
}


async def stats(
    engine: AsyncEngine, days: int, group_by: str = "offering"
) -> list[dict[str, object]]:
    """Only closed hours. Preserve operation and role even in provider totals."""
    end = int(time.time()) // 3600 * 3600
    fields = GROUPS[group_by]
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(f"""
            SELECT {fields},v.operation,v.role,{summed_counters()},
                   max(v.bucket)+3600 AS through
            FROM cataloghour v CROSS JOIN catalogstate s
            LEFT JOIN catalogmodel m ON m.id=v.model_id AND m.revision=s.revision
            LEFT JOIN catalogoffering o ON o.id=v.offering AND o.revision=s.revision
            WHERE v.bucket>=:start AND v.bucket<:end
            GROUP BY {fields},v.operation,v.role
            ORDER BY {fields},v.operation,v.role
        """),
            {"start": end - days * 86400, "end": end},
        )
    result = []
    for record in rows.mappings():
        row = dict(record)
        if "model_id" in row:
            row["model"] = row.pop("canonical_id") or row["model_id"]
        row["average_ms"] = round(row.pop("duration_ms") / row["calls"])
        row["p95_upper_ms"] = upper_bound(row.pop("histogram"))
        result.append(row)
    return result


async def manage(
    args: argparse.Namespace,
) -> list[dict[str, object]] | dict[str, object]:
    engine = db.engine()
    try:
        if args.command == "diff":
            package = await file_io(
                store.prepare, args.directory or CatalogSettings().catalog_directory
            )
            return await preview(engine, package)
        if args.command == "stats":
            return await stats(engine, args.days, args.group_by)
        if args.command == "refresh":
            if any(r["pinned"] for r in await history(engine)):
                raise ValueError("Catalog pinned. Run resume before refresh.")
            await store.synchronize(
                engine, int(time.time()), force=True, allow_removals=args.allow_removals
            )
        if args.command == "pin":
            await store.pin(engine, args.revision)
        if args.command == "resume":
            await store.pin(engine, None)
        return await history(engine)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="command")
    check = commands.add_parser(
        "check", help="Check the YAML without connecting to PostgreSQL"
    )
    check.add_argument("--directory", type=Path)
    commands.add_parser(
        "diff", help="Compare reviewed YAML with the active revision without publishing"
    ).add_argument("--directory", type=Path)
    commands.add_parser("history", help="Show the active and retained revisions")
    commands.add_parser(
        "pin", help="Select a retained revision and pause refresh"
    ).add_argument("revision")
    commands.add_parser(
        "resume", help="Resume automatic refresh on the next worker tick"
    )
    commands.add_parser("refresh", help="Publish local YAML now").add_argument(
        "--allow-removals",
        action="store_true",
        help="Allow replacement or removal of more than 20 percent of existing listings",
    )
    summary = commands.add_parser(
        "stats", help="Inspect installation-wide aggregate measurements"
    )
    summary.add_argument("--group-by", choices=GROUPS, default="offering")
    summary.add_argument(
        "--days", type=int, default=7, choices=range(1, 31), metavar="1..30"
    )
    args = parser.parse_args()
    try:
        if args.command == "check":
            package = store.prepare(
                args.directory or CatalogSettings().catalog_directory
            )
            result: object = {
                "revision": package.revision,
                "providers": len(json.loads(package.providers)),
                "models": package.model_count,
                "offerings": package.offering_count,
            }
        else:
            result = asyncio.run(manage(args))
    except (LookupError, ValueError, TypeError, OSError, RecursionError) as exc:
        parser.error(str(exc))
    except SQLAlchemyError:
        parser.error(
            "Cannot read or update the registry. Check the database and migrations."
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
