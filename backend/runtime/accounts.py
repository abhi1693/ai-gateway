"""Browser-only, identity-scoped workspace management and safe token inventory."""

import time
from contextlib import nullcontext
from typing import TYPE_CHECKING, Annotated, Any

import database as db
from browser_sessions import BrowserAccounts
from fastapi import FastAPI, HTTPException, Path, Response, params
from pydantic import Field, field_validator
from settings import DEFAULT_CATALOG_MINUTES, CatalogMinutes, Strict
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import Select
from token_policy import Policy, TokenState, snapshot

if TYPE_CHECKING:
    from caching.config import Cache
    from subscriptions import Subscriptions

W = db.Workspace
T = db.ApiToken
ROOT = "/api/account/workspaces"
WorkspaceID = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


class WorkspaceInput(Strict):
    model_catalog_minutes: CatalogMinutes = DEFAULT_CATALOG_MINUTES
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)

    @field_validator("name", "description", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("name", "description")
    @classmethod
    def printable(cls, value, info):
        text = (
            value.replace("\n", "").replace("\r", "")
            if info.field_name == "description"
            else value
        )
        if not text.isprintable():
            raise ValueError("Invalid workspace text")
        return value


class WorkspaceVersion(Strict):
    version: int = Field(ge=1)


class WorkspaceEdit(WorkspaceInput, WorkspaceVersion):
    pass


class WorkspaceDeletion(WorkspaceVersion):
    name: str = Field(min_length=1, max_length=80)


class WorkspaceSummary(WorkspaceVersion):
    model_catalog_minutes: CatalogMinutes
    id: str
    name: str
    description: str
    is_default: bool
    created: int
    token_count: int


class AccountInfo(BrowserAccounts):
    name: str | None
    email: str | None
    active_account: str
    workspaces: list[WorkspaceSummary]


class AccountToken(Strict):
    id: str
    name: str
    workspace_id: str
    created: int
    last_used: int | None
    status: TokenState
    expires: int | None


def summaries(who):
    count = select(func.count(T.id)).where(T.owner == W.id).scalar_subquery()
    return (
        select(
            W.id,
            W.name,
            W.description,
            func.coalesce(
                W.config["model_catalog_minutes"].as_integer(), DEFAULT_CATALOG_MINUTES
            ).label("model_catalog_minutes"),
            W.version,
            W.is_default,
            W.registered_at.label("created"),
            count.label("token_count"),
        )
        .where(W.identity == who, W.registered_at.is_not(None))
        .order_by(W.is_default.desc(), func.lower(W.name), W.id)
    )


async def existing(s, who, workspace_id, version):
    await db.lock_account(s, who)
    row = await s.scalar(
        select(W)
        .where(W.id == workspace_id, W.identity == who, W.registered_at.is_not(None))
        .with_for_update()
    )
    if not row:
        raise HTTPException(404, "Workspace not found")
    if row.version != version:
        raise HTTPException(409, "Workspace changed. Refresh the list and try again.")
    return row


async def check_name(s, who, name, exclude=None):
    taken = await s.scalar(
        select(W.id).where(
            W.identity == who, func.lower(W.name) == func.lower(name), W.id != exclude
        )
    )
    if taken:
        raise HTTPException(409, "A workspace with this name already exists.")


async def summary(s, row):
    await s.flush()
    return (
        (await s.exec(summaries(row.identity).where(W.id == row.id))).mappings().one()
    )


def install(
    api: FastAPI,
    session: params.Depends,
    engine: AsyncEngine,
    subscriptions: "Subscriptions | None",
    cache: "Cache",
) -> None:
    @api.get("/api/account", operation_id="getAccount", response_model=AccountInfo)
    async def account(response: Response, user=session):
        response.headers["Cache-Control"] = "no-store"
        async with AsyncSession(engine) as s:
            browser = await user["browser"].choices(s)
            rows = (await s.exec(summaries(user["identity"]))).mappings().all()
        return {
            "name": user.get("name"),
            "email": user.get("email"),
            **browser.model_dump(),
            "workspaces": rows,
        }

    @api.get(
        "/api/account/tokens",
        operation_id="getAccountTokens",
        response_model=list[AccountToken],
    )
    async def tokens(response: Response, user=session):
        response.headers["Cache-Control"] = "no-store"
        # No secret, digest, provider credential or policy grant in an account overview.
        query = (
            Select[str, str, str, int, dict[str, Any], dict[str, Any]](
                col(T.id),
                col(T.label),
                col(T.owner),
                col(T.created),
                col(T.policy),
                col(T.activity),
            )
            .where(col(T.owner).in_(db.owned_workspaces(user["identity"])))
            .order_by(col(T.created).desc(), col(T.id))
        )
        async with AsyncSession(engine) as s:
            rows = (await s.exec(query)).all()
        now = time.time()
        inventory = []
        for identifier, name, owner, created, raw_policy, activity in rows:
            policy = Policy.model_validate(raw_policy)
            inventory.append(
                AccountToken(
                    id=identifier,
                    name=name,
                    workspace_id=owner,
                    created=created,
                    last_used=activity.get("last_used"),
                    expires=policy.expires,
                    status=snapshot(policy, activity, now)["status"],
                )
            )
        return inventory

    @api.post(
        ROOT,
        operation_id="createWorkspace",
        status_code=201,
        response_model=WorkspaceSummary,
    )
    async def create(body: WorkspaceInput, user=session):
        who = user["identity"]
        async with AsyncSession(engine) as s, s.begin():
            await db.lock_account(s, who)
            await check_name(s, who, body.name)
            row = db.new_workspace(
                who, is_default=False, name=body.name, description=body.description
            )
            row.config["model_catalog_minutes"] = body.model_catalog_minutes
            s.add(row)
            return await summary(s, row)

    @api.put(
        ROOT + "/{workspace_id}",
        operation_id="updateWorkspace",
        response_model=WorkspaceSummary,
    )
    async def edit(workspace_id: WorkspaceID, body: WorkspaceEdit, user=session):
        async with AsyncSession(engine) as s, s.begin():
            row = await existing(s, user["identity"], workspace_id, body.version)
            await check_name(s, row.identity, body.name, row.id)
            row.name, row.description = body.name, body.description
            if (
                "model_catalog_minutes" in body.model_fields_set
                and row.config.get("model_catalog_minutes", DEFAULT_CATALOG_MINUTES)
                != body.model_catalog_minutes
            ):
                row.config = {
                    **row.config,
                    "model_catalog_minutes": body.model_catalog_minutes,
                }
                row.revision += 1
            row.version += 1
            return await summary(s, row)

    @api.put(
        ROOT + "/{workspace_id}/default",
        operation_id="setDefaultWorkspace",
        response_model=WorkspaceSummary,
    )
    async def choose(workspace_id: WorkspaceID, body: WorkspaceVersion, user=session):
        async with AsyncSession(engine) as s, s.begin():
            row = await existing(s, user["identity"], workspace_id, body.version)
            if not row.is_default:
                previous = await s.scalar(
                    select(W)
                    .where(W.identity == row.identity, W.is_default)
                    .with_for_update()
                )
                previous.is_default = False
                previous.version += 1
                await s.flush()
                row.is_default = True
                row.version += 1
            return await summary(s, row)

    @api.delete(
        ROOT + "/{workspace_id}", operation_id="deleteWorkspace", status_code=204
    )
    async def remove(workspace_id: WorkspaceID, body: WorkspaceDeletion, user=session):
        # Serialize with device sign-in. Never orphan an on-disk subscription home.
        guard = subscriptions.lock(workspace_id) if subscriptions else nullcontext()
        async with guard, AsyncSession(engine) as s, s.begin():
            row = await existing(s, user["identity"], workspace_id, body.version)
            if row.is_default:
                raise HTTPException(
                    409, "Make another workspace the default before deleting this one."
                )
            if row.name != body.name:
                raise HTTPException(
                    409, "Enter the current workspace name to confirm deletion."
                )
            if row.config["accounts"] or (
                subscriptions and workspace_id in subscriptions.pending
            ):
                raise HTTPException(
                    409,
                    "Disconnect subscriptions and cancel pending device sign-ins first.",
                )
            pending = (
                select(db.InferenceJob.id)
                .where(
                    db.InferenceJob.owner == row.id, db.InferenceJob.finished.is_(None)
                )
                .limit(1)
            )
            active = (
                select(db.AdmissionLease.trace_id)
                .where(
                    db.AdmissionLease.owner == row.id,
                    db.AdmissionLease.expires > time.time(),
                )
                .limit(1)
            )
            if await s.scalar(pending) or await s.scalar(active):
                raise HTTPException(
                    409,
                    "Wait for active requests to finish and cancel or finish pending jobs first.",
                )
            await s.delete(row)
        await cache.purge(workspace_id)
