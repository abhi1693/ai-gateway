"""Publish validated catalog revisions with one atomic PostgreSQL pointer swap."""

import hashlib
import json
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from async_work import file_io
from providers import BUILTINS
from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession

from .schema import Offering, kinds
from .sources import CatalogSettings, read_catalog

LOG = logging.getLogger("metadata")


def encode(data: object) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def hints(item: Offering) -> dict[str, int | float | bool]:
    """No subscription prices, cross-channel assumptions or variable-rate estimates."""
    facts = item.facts
    result: dict[str, int | float | bool] = {}
    if facts.operation in ("chat", "embedding"):
        for key, val in (
            (
                "context",
                facts.context
                or (facts.input_limit if facts.operation == "embedding" else None),
            ),
            ("output", facts.output_limit),
            ("reasoning", facts.reasoning),
            ("structured_outputs", facts.structured),
        ):
            if val is not None:
                result[key] = val
        for key, modes in (("input", facts.inputs), ("output", facts.outputs)):
            if modes:
                for medium in ("text", "audio", "image", "video", "file"):
                    result[key + "_" + medium] = medium in kinds(modes)
        for price in facts.prices:
            if (
                price.medium == "text"
                and price.unit == "token"
                and not price.variable
                and not price.conditional
                and item.channel == "api"
            ):
                result[price.direction + "_usd"] = price.usd
    return result


@dataclass(frozen=True)
class Publication:
    revision: str
    model_count: int
    offering_count: int
    providers: str
    models: str
    offerings: str


def prepare(directory: Path) -> Publication:
    profiles, entries = read_catalog(directory)
    names = {item.id: item.name for item in BUILTINS}
    providers = [
        {"id": k, "name": names[k], "profile": profiles[k].model_dump()}
        for k in sorted(profiles)
    ]
    models = {}
    offerings = []

    for item in entries:
        # Only the base listing owns the release name and summary. Changing
        # a host's label or display priority cannot rename the model globally.
        if item.defines_model:
            f = item.facts
            models[item.model_id] = {
                "id": item.model_id,
                "canonical_id": item.canonical_id,
                "name": f.name,
                "description": f.description,
                "family": f.family,
                "released": f.released,
            }
        offerings.append(
            dict(
                id=item.id,
                model_id=item.model_id,
                hints=hints(item),
                **item.model_dump(exclude={"canonical_id"}, exclude_none=True),
            )
        )
    provider_json = encode(providers)
    model_json = encode(list(models.values()))
    offering_json = encode(offerings)
    revision = hashlib.sha256(
        (provider_json + model_json + offering_json).encode()
    ).hexdigest()[:24]
    return Publication(
        revision, len(models), len(offerings), provider_json, model_json, offering_json
    )


async def provider_profiles(
    session: AsyncSession,
) -> Sequence[Row[str, str, dict[str, object]]]:
    """Read only the active, reviewed provider profiles, without model listings."""
    conn = await session.connection()
    return (
        await conn.execute(
            text("""
        SELECT p.id, p.name, p.profile
        FROM catalogprovider p JOIN catalogstate s ON s.revision = p.revision
        ORDER BY lower(p.name)
    """)
        )
    ).all()


async def publish(
    conn: AsyncConnection,
    package: Publication,
    now: int,
    *,
    expected: str | None = None,
    allow_removals: bool = False,
) -> bool:
    state = (
        await conn.execute(
            text("""
        SELECT s.revision,s.pinned,r.offering_count FROM catalogstate s
        JOIN catalogrevision r ON s.revision=r.id FOR UPDATE OF s
    """)
        )
    ).first()
    if state and (
        state.pinned or (expected is not None and state.revision != expected)
    ):
        return False
    if state and state.revision == package.revision:
        await conn.execute(
            text("UPDATE catalogstate SET checked=:now,failed=NULL"), {"now": now}
        )
        return False
    if state and not allow_removals:
        # A bulk replacement can lose the entire old catalog with no net change.
        retained = await conn.scalar(
            text("""
            SELECT count(*) FROM catalogoffering o
            JOIN jsonb_to_recordset(CAST(:rows AS jsonb)) incoming(id text,model_id text)
              ON incoming.id=o.id AND incoming.model_id=o.model_id
            WHERE o.revision=:rev
        """),
            {"rows": package.offerings, "rev": state.revision},
        )
        if retained is None or retained * 5 < state.offering_count * 4:
            raise ValueError("Large catalog removal requires operator review")
    created = await conn.scalar(
        text("""
        INSERT INTO catalogrevision(id,published,model_count,offering_count)
        VALUES(:rev,:now,:models,:offerings) ON CONFLICT DO NOTHING RETURNING id
    """),
        {
            "rev": package.revision,
            "now": now,
            "models": package.model_count,
            "offerings": package.offering_count,
        },
    )
    if created:
        for table, columns, rows in (
            ("catalogprovider", "id text,name text,profile jsonb", package.providers),
            (
                "catalogmodel",
                "id text,canonical_id text,name text,description text,family text,released text",
                package.models,
            ),
            (
                "catalogoffering",
                "id text,provider text,model_id text,channel text,upstream_id text,source text,reviewed text,hints jsonb,facts jsonb",
                package.offerings,
            ),
        ):
            await conn.execute(
                text(f"""
                INSERT INTO {table} SELECT :rev, r.*
                FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS r({columns})
            """),
                {"rev": created, "rows": rows},
            )
    await conn.execute(
        text("""
        INSERT INTO catalogstate(singleton,revision,checked) VALUES (true,:rev,:now)
        ON CONFLICT(singleton) DO UPDATE SET revision=excluded.revision,checked=excluded.checked,failed=NULL
    """),
        {"rev": package.revision, "now": now},
    )
    # Keep two prior snapshots. Calls keep their stable IDs independently.
    await conn.execute(
        text("""
        DELETE FROM catalogrevision WHERE id IN (
            SELECT id FROM catalogrevision WHERE id<>:current ORDER BY published DESC,id DESC OFFSET 2
        )
    """),
        {"current": package.revision},
    )
    return True


async def install(conn: AsyncConnection) -> None:
    if not await conn.scalar(text("SELECT revision FROM catalogstate")):
        package = await file_io(prepare, CatalogSettings().catalog_directory)
        await publish(conn, package, int(time.time()))


async def synchronize(
    engine: AsyncEngine,
    now: int,
    *,
    settings: CatalogSettings | None = None,
    force: bool = False,
    allow_removals: bool = False,
) -> str | None:
    settings = settings or CatalogSettings()
    async with engine.connect() as conn:
        state = (await conn.execute(text("SELECT * FROM catalogstate"))).one()
        if state.pinned or (
            not force
            and now - max(state.checked, state.failed or 0)
            < settings.catalog_refresh_seconds
        ):
            return None
    try:
        package = await file_io(prepare, settings.catalog_directory)
        async with engine.begin() as conn:
            if await publish(
                conn,
                package,
                now,
                expected=state.revision,
                allow_removals=allow_removals,
            ):
                LOG.info(
                    "Published catalog %s (%d models)",
                    package.revision,
                    package.model_count,
                )
                return package.revision
    except (ValueError, TypeError, LookupError, OSError, RecursionError) as exc:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE catalogstate SET failed=:now WHERE revision=:id AND NOT pinned"
                ),
                {"now": now, "id": state.revision},
            )
        if force:
            raise
        LOG.warning(
            "Kept model catalog %s after a failed update (%s). Run python -m model_registry check.",
            state.revision,
            type(exc).__name__,
        )
    return None


async def pin(engine: AsyncEngine, revision: str | None) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("SELECT * FROM catalogstate FOR UPDATE"))
        if revision is None:
            await conn.execute(
                text("UPDATE catalogstate SET pinned=false,failed=NULL,checked=0")
            )
            return
        if not await conn.scalar(
            text("SELECT id FROM catalogrevision WHERE id=:id"), {"id": revision}
        ):
            raise ValueError("Unknown revision")
        await conn.execute(
            text(
                "UPDATE catalogstate SET pinned=true,revision=:id,failed=NULL,checked=:now"
            ),
            {"id": revision, "now": int(time.time())},
        )
