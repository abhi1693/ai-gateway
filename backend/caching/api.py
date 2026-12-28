"""Signed-in account and workspace cache management."""

import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any

from api.errors import error_response
from config.settings import CacheID, Name, Strict
from fastapi import FastAPI, HTTPException, Request, Response, params
from pydantic import Field
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import audit
from storage import database as db

from . import inspection
from .config import Activity, Cache, Configuration, Connection
from .policy import CacheSettings, Defaults
from .store import CacheUsage, MemoryStore

CACHE_NOT_FOUND = "Cache not found."

ACCOUNT = "/api/account/caching"
WORKSPACE = "/api/workspace/caching"
CONNECTIONS = WORKSPACE + "/connections"


class CacheRevision(Strict):
    revision: int = Field(ge=1)


class DefaultChange(CacheRevision):
    defaults: Defaults


class AccountCaching(DefaultChange):
    gateway: CacheSettings


class WorkspaceChange(DefaultChange):
    account_revision: int = Field(ge=1)
    connection_id: CacheID


class SaveConnection(Connection, CacheRevision):
    make_default: bool = False


class ConnectionID(Strict):
    id: CacheID


class ConnectionInfo(Connection, ConnectionID):
    available: bool
    aliases: list[str]
    usage: CacheUsage
    activity: Activity
    capacity_bytes: int
    entry_bytes: int


class DriverInfo(Strict):
    key: str
    label: str
    capabilities: list[str]
    fields: list[str]
    defaults: dict[str, int]
    maximum: dict[str, int]


class WorkspaceCaching(WorkspaceChange):
    account: Defaults
    gateway: CacheSettings
    connections: list[ConnectionInfo]
    drivers: list[DriverInfo]


class TestResult(Strict):
    ok: bool
    duration_ms: int


class Purged(Strict):
    removed: int


def check_revision(actual: int, expected: int) -> None:
    if actual != expected:
        raise HTTPException(409, "Cache settings changed. Reload before saving.")


def references(row: db.Workspace, cid: str) -> list[str]:
    return sorted(
        name
        for name, alias in row.config.get("aliases", {}).items()
        if alias.get("cache", {}).get("response", {}).get("connection_id") == cid
    )


def saved(row: db.Workspace, revision: int) -> Configuration:
    check_revision(row.cache_revision, revision)
    return Configuration.model_validate(row.cache_config)


def update(
    row: db.Workspace | db.AccountProfile, config: Configuration | Defaults
) -> None:
    row.cache_config = config.model_dump()
    row.cache_revision += 1


@dataclass(frozen=True, slots=True)
class _CacheAdmin:
    engine: AsyncEngine
    cache: Cache

    async def account_save(
        self, body: DefaultChange, user: dict[str, Any]
    ) -> CacheRevision:
        who = user["identity"]
        async with AsyncSession(self.engine) as s, s.begin():
            await db.lock_account(s, who)
            await s.exec(
                insert(db.AccountProfile).values(identity=who).on_conflict_do_nothing()
            )
            row = await s.get(db.AccountProfile, who, with_for_update=True)
            if row is None:
                raise HTTPException(409, "Account is unavailable.")
            check_revision(row.cache_revision, body.revision)
            if Defaults.model_validate(row.cache_config) == body.defaults:
                return CacheRevision(revision=row.cache_revision)
            update(row, body.defaults)
            actor = await audit.writer(s, who, user["member"])
            audit.record(s, actor, "cache_defaults_updated", user["account"], "Account")
            owners = (await s.exec(db.owned_workspaces(who))).all()
        for owner in owners:
            await self.cache.purge(owner)
        return CacheRevision(revision=body.revision + 1)

    async def workspace(self, user: dict[str, Any]) -> WorkspaceCaching:
        async with AsyncSession(self.engine) as s:
            row = await db.require_workspace(s, user["owner"])
            profile = await s.get(db.AccountProfile, user["identity"])
            cfg = Configuration.model_validate(row.cache_config)
            items = []
            self.cache.expire()
            for cid, connection in self.cache.connections(cfg):
                store = self.cache.stores.get(connection.driver)
                limits = self.cache.limits(row.id, cid, connection)
                available = await self.cache.available(connection)
                usage = (
                    store.usage(limits.bucket)
                    if isinstance(store, MemoryStore)
                    else CacheUsage()
                )
                items.append(
                    ConnectionInfo(
                        **connection.model_dump(),
                        id=cid,
                        available=available,
                        usage=usage,
                        aliases=references(row, cid),
                        capacity_bytes=limits.capacity,
                        entry_bytes=limits.entry,
                        activity=self.cache.activity.get(limits.bucket, Activity()),
                    )
                )
            return WorkspaceCaching(
                revision=row.cache_revision,
                gateway=self.cache.settings,
                account_revision=profile.cache_revision if profile else 1,
                account=Defaults.model_validate(
                    profile.cache_config if profile else {}
                ),
                defaults=cfg.defaults,
                connection_id=cfg.connection_id,
                connections=items,
                drivers=[
                    DriverInfo(
                        key=d.key,
                        label=d.label,
                        capabilities=sorted(d.capabilities),
                        fields=list(d.options.model_fields),
                        defaults=d.options.defaults(self.cache.settings),
                        maximum=d.options.maximum(self.cache.settings),
                    )
                    for d in self.cache.drivers.installed.values()
                ],
            )

    async def workspace_save(
        self, body: WorkspaceChange, user: dict[str, Any]
    ) -> CacheRevision:
        async with AsyncSession(self.engine) as s, s.begin():
            await db.lock_account(s, user["identity"])
            row = await db.require_workspace(s, user["owner"], lock=True)
            profile = await s.get(db.AccountProfile, user["identity"])
            check_revision(
                profile.cache_revision if profile else 1, body.account_revision
            )
            cfg = saved(row, body.revision)
            selected = self.cache.connection(cfg, body.connection_id)
            if not selected or (
                body.connection_id != cfg.connection_id
                and not await self.cache.available(selected)
            ):
                raise HTTPException(422, "Choose an available cache in this workspace.")
            changed = cfg.defaults != body.defaults
            if changed:
                cfg.epoch += 1
            if cfg.connection_id != body.connection_id:
                cfg.default_epoch += 1
            cfg.connection_id = body.connection_id
            cfg.defaults = body.defaults
            update(row, cfg)
            await audit.workspace(s, user, "cache_defaults_updated", row.id, row.name)
        if changed:
            await self.cache.purge(user["owner"])
        return CacheRevision(revision=body.revision + 1)

    def validate(self, connection: Connection) -> None:
        if not self.cache.valid(connection):
            raise HTTPException(
                422, "Choose an installed driver and limits within the router maximum."
            )

    def require_connection(self, cfg: Configuration, cid: str) -> Connection:
        connection = self.cache.connection(cfg, cid)
        if connection is None:
            raise HTTPException(404, CACHE_NOT_FOUND)
        return connection

    async def save(
        self, user: dict[str, Any], body: SaveConnection, cid: str | None = None
    ) -> ConnectionID:
        owner = user["owner"]
        self.validate(body)
        async with AsyncSession(self.engine) as s, s.begin():
            row = await db.require_workspace(s, owner, lock=True)
            cfg = saved(row, body.revision)
            if cid == "local":
                raise HTTPException(409, "The router manages the Local cache.")
            previous = self.require_connection(cfg, cid) if cid else None
            if any(
                key != cid and value.name.casefold() == body.name.casefold()
                for key, value in self.cache.connections(cfg)
            ):
                raise HTTPException(409, "A cache with this name already exists.")
            if cid is None and len(cfg.connections) >= 32:
                raise HTTPException(409, "This workspace already has 32 custom caches.")
            cid = cid or secrets.token_hex(16)
            if previous and previous.driver != body.driver:
                raise HTTPException(
                    409, "Create a new connection to change the driver."
                )
            conn = Connection.model_validate(
                body.model_dump(exclude={"revision", "make_default"})
            )
            cfg.connections[cid] = conn
            if body.make_default and cfg.connection_id != cid:
                if not await self.cache.available(conn):
                    raise HTTPException(
                        422, "Choose an available cache in this workspace."
                    )
                cfg.default_epoch += 1
                cfg.connection_id = cid
            update(row, cfg)
            await audit.workspace(s, user, "cache_saved", cid, conn.name)
        store = self.cache.stores[conn.driver]
        if isinstance(store, MemoryStore):
            store.resize(self.cache.limits(owner, cid, conn))
        return ConnectionID(id=cid)

    async def remove(
        self,
        cid: CacheID,
        revision: int,
        user: dict[str, Any],
        replacement_id: CacheID | None = None,
    ) -> None:
        async with AsyncSession(self.engine) as s, s.begin():
            row = await db.require_workspace(s, user["owner"], lock=True)
            cfg = saved(row, revision)
            removed = self.require_connection(cfg, cid)
            if references(row, cid):
                raise HTTPException(
                    409,
                    "Reassign explicit alias references before deleting this cache.",
                )
            if cfg.connection_id == cid:
                replacement = (
                    self.cache.connection(cfg, replacement_id)
                    if replacement_id
                    else None
                )
                if (
                    replacement_id is None
                    or replacement_id == cid
                    or not replacement
                    or not await self.cache.available(replacement)
                ):
                    raise HTTPException(
                        409,
                        "Choose a different available workspace default before deleting this cache.",
                    )
                cfg.connection_id = replacement_id
                cfg.default_epoch += 1
            elif replacement_id is not None:
                raise HTTPException(
                    409, "Only the current default needs a replacement."
                )
            if cid == "local":
                cfg.local_removed = True
            else:
                del cfg.connections[cid]
            update(row, cfg)
            await audit.workspace(s, user, "cache_removed", cid, removed.name)
        await self.cache.purge(user["owner"], "connection", cid)


def install(
    api: FastAPI,
    session: params.Depends,
    account_session: params.Depends,
    engine: AsyncEngine,
    cache: Cache,
    require: Callable[[Request], Awaitable[dict[str, Any]]],
) -> None:
    inspection.install(api, require, engine, cache, CONNECTIONS + "/{cid}/entries")

    admin = _CacheAdmin(engine, cache)

    @api.get(ACCOUNT, operation_id="getAccountCaching")
    async def account(
        response: Response, user: Annotated[dict[str, Any], account_session]
    ) -> AccountCaching:
        response.headers["Cache-Control"] = "no-store"
        async with AsyncSession(engine) as s:
            row = await s.get(db.AccountProfile, user["identity"])
            return AccountCaching(
                revision=row.cache_revision if row else 1,
                defaults=Defaults.model_validate(row.cache_config if row else {}),
                gateway=cache.settings,
            )

    @api.put(
        ACCOUNT,
        operation_id="saveAccountCaching",
        responses={
            409: error_response(
                "The account is unavailable or its cache settings changed."
            )
        },
    )
    async def account_save(
        body: DefaultChange, user: Annotated[dict[str, Any], account_session]
    ) -> CacheRevision:
        return await admin.account_save(body, user)

    @api.get(WORKSPACE, operation_id="getWorkspaceCaching")
    async def workspace(
        response: Response, user: Annotated[dict[str, Any], session]
    ) -> WorkspaceCaching:
        response.headers["Cache-Control"] = "no-store"
        return await admin.workspace(user)

    @api.put(
        WORKSPACE,
        operation_id="saveWorkspaceCaching",
        responses={
            409: error_response("The account or workspace cache settings changed."),
            422: error_response("The input or workspace cache selection is invalid."),
        },
    )
    async def workspace_save(
        body: WorkspaceChange, user: Annotated[dict[str, Any], session]
    ) -> CacheRevision:
        return await admin.workspace_save(body, user)

    @api.post(
        WORKSPACE + "/test",
        operation_id="testCache",
        responses={
            422: error_response("The input, cache driver or limits are invalid."),
        },
    )
    async def test(
        body: Connection, user: Annotated[dict[str, Any], session]
    ) -> TestResult:
        admin.validate(body)
        start = time.monotonic()
        try:
            ok = await cache.probe(body)
        except (OSError, RuntimeError, ValueError):
            ok = False
        return TestResult(ok=ok, duration_ms=round((time.monotonic() - start) * 1000))

    @api.post(
        CONNECTIONS,
        operation_id="connectCache",
        responses={
            409: error_response(
                "Cache settings changed, the name is taken or the connection limit was reached."
            ),
            422: error_response(
                "The connection is invalid or cannot be used as the default."
            ),
        },
        status_code=201,
    )
    async def create(
        body: SaveConnection, user: Annotated[dict[str, Any], session]
    ) -> ConnectionID:
        return await admin.save(user, body)

    @api.put(
        CONNECTIONS + "/{cid}",
        operation_id="editCache",
        responses={
            404: error_response(CACHE_NOT_FOUND),
            409: error_response(
                "Cache settings changed, the name is taken or the driver cannot be changed."
            ),
            422: error_response(
                "The connection is invalid or cannot be used as the default."
            ),
        },
    )
    async def edit(
        cid: CacheID, body: SaveConnection, user: Annotated[dict[str, Any], session]
    ) -> ConnectionID:
        return await admin.save(user, body, cid)

    @api.delete(
        CONNECTIONS + "/{cid}",
        operation_id="disconnectCache",
        status_code=204,
        responses={
            404: error_response(CACHE_NOT_FOUND),
            409: error_response(
                "The cache still has references or needs a valid replacement."
            ),
        },
    )
    async def remove(
        cid: CacheID,
        revision: int,
        user: Annotated[dict[str, Any], session],
        replacement_id: CacheID | None = None,
    ) -> None:
        await admin.remove(cid, revision, user, replacement_id)

    stale = error_response("Cache settings changed. Refresh before clearing the cache.")

    @api.post(
        CONNECTIONS + "/{cid}/clear",
        operation_id="clearCache",
        responses={404: error_response(CACHE_NOT_FOUND), 409: stale},
    )
    async def clear(
        cid: CacheID, body: CacheRevision, user: Annotated[dict[str, Any], session]
    ) -> Purged:
        async with AsyncSession(engine) as s, s.begin():
            row = await db.require_workspace(s, user["owner"], lock=True)
            admin.require_connection(saved(row, body.revision), cid)
        return Purged(removed=await cache.purge(user["owner"], "connection", cid))

    @api.post(
        WORKSPACE + "/clear", operation_id="clearWorkspaceCache", responses={409: stale}
    )
    async def clear_all(
        body: CacheRevision, user: Annotated[dict[str, Any], session]
    ) -> Purged:
        async with AsyncSession(engine) as s:
            saved(await db.require_workspace(s, user["owner"]), body.revision)
        return Purged(removed=await cache.purge(user["owner"]))

    @api.post(
        WORKSPACE + "/aliases/{name}/clear",
        operation_id="clearAliasCache",
        responses={404: error_response("Alias not found.")},
    )
    async def clear_alias(
        name: Name, user: Annotated[dict[str, Any], session]
    ) -> Purged:
        async with AsyncSession(engine) as s:
            row = await db.require_workspace(s, user["owner"])
            if name not in row.config.get("aliases", {}):
                raise HTTPException(404, "Alias not found.")
        return Purged(removed=await cache.purge(user["owner"], "alias", name))
