"""Read-only, operator-side comparison of reviewed files with the active catalog."""

import json
from collections.abc import Iterator, Sequence
from typing import Any

from concurrency.async_work import compute
from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncEngine

from .store import Publication


def fields(
    before: dict[str, object], after: dict[str, object], prefix: str = ""
) -> Iterator[str]:
    """List changed fields without printing model descriptions or entire records."""
    for key in sorted(before.keys() | after.keys()):
        left, right = before.get(key), after.get(key)
        if left == right:
            continue
        name = prefix + key
        if isinstance(left, dict) and isinstance(right, dict):
            yield from fields(left, right, name + ".")
        else:
            yield name


def compare(
    state: Row[str, bool],
    current: dict[str, Sequence[dict[str, Any]]],
    package: Publication,
) -> dict[str, object]:
    report: dict[str, object] = {
        "active": state.revision,
        "candidate": package.revision,
        "pinned": state.pinned,
    }
    for kind, data in (
        ("providers", package.providers),
        ("models", package.models),
        ("listings", package.offerings),
    ):
        new = {item["id"]: item for item in json.loads(data)}
        old = {row["id"]: row for row in current[kind]}

        def label(record: dict[str, Any], kind: str = kind) -> str:
            if kind == "listings":
                return "/".join(
                    record[k] for k in ("provider", "channel", "upstream_id")
                )
            identifier: str = record.get("canonical_id", record["id"])
            return identifier

        changes = {}
        remapped = 0
        for key in old.keys() & new.keys():
            changed = list(fields(old[key], new[key]))
            if changed:
                changes[label(new[key])] = changed
                remapped += int("model_id" in changed)
        removed_ids = sorted(label(old[k]) for k in old.keys() - new.keys())
        report[kind] = {
            "added": sorted(label(new[k]) for k in new.keys() - old.keys()),
            "removed": removed_ids,
            "changed": dict(sorted(changes.items())),
        }
        if kind == "listings":
            removed = len(removed_ids) + remapped
            report["requires_allow_removals"] = removed * 5 > len(old)
    return report


async def preview(engine: AsyncEngine, package: Publication) -> dict[str, object]:
    async with engine.connect() as conn:
        await conn.execute(
            text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        )
        state = (
            await conn.execute(text("SELECT revision,pinned FROM catalogstate"))
        ).one()
        current = {}
        for key, table in (
            ("providers", "catalogprovider"),
            ("models", "catalogmodel"),
            ("listings", "catalogoffering"),
        ):
            current[key] = (
                (
                    await conn.execute(
                        text(
                            f"SELECT to_jsonb(record)-'revision' FROM {table} AS record WHERE revision=:active"
                        ),
                        {"active": state.revision},
                    )
                )
                .scalars()
                .all()
            )
    return await compute(compare, state, current, package)
