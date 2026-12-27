"""Browser-only, identity-scoped workspace management and safe token inventory."""

import time
from contextlib import nullcontext
from typing import TYPE_CHECKING, Annotated, Any

from api.errors import OrganizationRequired, error_response
from config.settings import DEFAULT_CATALOG_MINUTES, CatalogMinutes, Strict
from costs.retention import retain
from fastapi import FastAPI, HTTPException, Path, Response, params
from identity.access import Role
from identity.token_policy import Policy, TokenState, snapshot
from pydantic import Field, ValidationInfo, field_validator
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.ext.asyncio import AsyncSession as SQLAlchemySession
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import Select
from storage import audit
from storage import database as db

if TYPE_CHECKING:
    from api.subscriptions import Subscriptions
    from caching.config import Cache

W = db.Workspace
T = db.ApiToken
ROOT = "/api/account/workspaces"
WorkspaceID = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


def printable_text(value: str) -> str:
    if not value.isprintable():
        raise ValueError("Invalid text")
    return value


class WorkspaceInput(Strict):
    model_catalog_minutes: CatalogMinutes = DEFAULT_CATALOG_MINUTES
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)

    @field_validator("name", "description", mode="before")
    @classmethod
    def trim(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("name", "description")
    @classmethod
    def printable(cls, value: str, info: ValidationInfo) -> str:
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


class AccountRef(Strict):
    id: str
    name: str
    # Whether this is the signed-in person's own account.
    own: bool
    role: Role
    created: int


def account_ref(org: db.Organization, role: str, who: str) -> AccountRef:
    return AccountRef.model_validate(
        {
            "id": org.public_id,
            "name": org.name,
            "own": org.id == who,
            "role": role,
            "created": org.created,
        }
    )


async def joined_accounts(s: AsyncSession, who: str) -> list[AccountRef]:
    org, member = db.Organization, db.Membership
    rows = await s.exec(
        select(org, member.role)
        .join(member, col(member.organization) == col(org.id))
        .where(member.identity == who)
        .order_by((col(org.id) == who).desc(), func.lower(col(org.name)), col(org.id))
    )
    return [account_ref(row, role, who) for row, role in rows]


class AccountInfo(Strict):
    avatar_url: str | None = None
    name: str | None
    email: str | None
    csrf_token: str
    workspaces: list[WorkspaceSummary]
    # The account this response describes, then every one the person can open.
    account: AccountRef
    accounts: list[AccountRef]


class AccountToken(Strict):
    id: str
    name: str
    workspace_id: str
    created: int
    last_used: int | None
    status: TokenState
    expires: int | None


SummaryQuery = Select[str, str, str, int, int, bool, int | None, int]


def summaries(who: str) -> SummaryQuery:
    count = (
        select(func.count(col(T.id))).where(col(T.owner) == col(W.id)).scalar_subquery()
    )
    return (
        SummaryQuery(
            col(W.id),
            col(W.name),
            col(W.description),
            func.coalesce(
                col(W.config)["model_catalog_minutes"].as_integer(),
                DEFAULT_CATALOG_MINUTES,
            ).label("model_catalog_minutes"),
            col(W.version),
            col(W.is_default),
            col(W.registered_at).label("created"),
            count.label("token_count"),
        )
        .where(col(W.identity) == who, col(W.registered_at).is_not(None))
        .order_by(col(W.is_default).desc(), func.lower(col(W.name)), col(W.id))
    )


async def existing(s: AsyncSession, who: str, workspace_id: str, version: int) -> W:
    await db.lock_account(s, who)
    row = await s.scalar(
        select(W)
        .where(
            col(W.id) == workspace_id,
            col(W.identity) == who,
            col(W.registered_at).is_not(None),
        )
        .with_for_update()
    )
    if not row:
        raise HTTPException(404, "Workspace not found")
    if row.version != version:
        raise HTTPException(409, "Workspace changed. Refresh the list and try again.")
    return row


async def check_name(
    s: AsyncSession, who: str, name: str, exclude: str | None = None
) -> None:
    taken = await s.scalar(
        select(col(W.id)).where(
            col(W.identity) == who,
            func.lower(col(W.name)) == func.lower(name),
            col(W.id) != exclude,
        )
    )
    if taken:
        raise HTTPException(409, "A workspace with this name already exists.")


async def summary(s: AsyncSession, row: W, identity: str) -> WorkspaceSummary:
    await s.flush()
    query = summaries(identity).where(col(W.id) == row.id)
    result = await SQLAlchemySession.execute(s, query)
    return WorkspaceSummary.model_validate(dict(result.mappings().one()))


async def check_deletion(
    s: AsyncSession, row: W, name: str, subscriptions: "Subscriptions | None"
) -> None:
    if row.is_default:
        raise HTTPException(
            409, "Make another workspace the default before deleting this one."
        )
    if row.name != name:
        raise HTTPException(
            409, "Enter the current workspace name to confirm deletion."
        )
    if row.config["accounts"] or (subscriptions and row.id in subscriptions.pending):
        raise HTTPException(
            409,
            "Disconnect subscriptions and cancel pending device sign-ins first.",
        )
    pending = (
        select(db.InferenceJob.id)
        .where(
            col(db.InferenceJob.owner) == row.id,
            col(db.InferenceJob.finished).is_(None),
        )
        .limit(1)
    )
    active = (
        select(db.AdmissionLease.trace_id)
        .where(
            col(db.AdmissionLease.owner) == row.id,
            col(db.AdmissionLease.expires) > time.time(),
        )
        .limit(1)
    )
    if await s.scalar(pending) or await s.scalar(active):
        raise HTTPException(
            409,
            "Wait for active requests to finish and cancel or finish pending jobs first.",
        )


def install(
    api: FastAPI,
    session: params.Depends,
    engine: AsyncEngine,
    subscriptions: "Subscriptions | None",
    cache: "Cache",
) -> None:
    missing_workspace = error_response("Workspace not found.")

    @api.get(
        "/api/account",
        operation_id="getAccount",
        responses={
            403: {
                **error_response("Account access denied."),
                "headers": {
                    OrganizationRequired.header: {
                        "description": "Present when the person has no organization.",
                        "schema": {"type": "string", "enum": ["true"]},
                    }
                },
            },
            404: error_response("The selected account or workspace is unavailable."),
        },
    )
    async def account(
        response: Response, user: Annotated[dict[str, Any], session]
    ) -> AccountInfo:
        response.headers["Cache-Control"] = "no-store"
        async with AsyncSession(engine) as s:
            rows = (
                (await SQLAlchemySession.execute(s, summaries(user["identity"])))
                .mappings()
                .all()
            )
            accounts = await joined_accounts(s, user["member"])
        # Access may have ended after the request dependency ran.
        active = next((a for a in accounts if a.id == user["account"]), None)
        if active is None:
            raise HTTPException(404, "Account not found")
        return AccountInfo.model_validate(
            {
                "avatar_url": user.get("avatar_url"),
                "name": user.get("name"),
                "email": user.get("email"),
                "csrf_token": user["csrf"],
                "workspaces": [dict(row) for row in rows],
                "account": active,
                "accounts": accounts,
            }
        )

    @api.get(
        "/api/account/tokens",
        operation_id="getAccountTokens",
    )
    async def tokens(
        response: Response, user: Annotated[dict[str, Any], session]
    ) -> list[AccountToken]:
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
        responses={409: error_response("A workspace with this name already exists.")},
        status_code=201,
    )
    async def create(
        body: WorkspaceInput, user: Annotated[dict[str, Any], session]
    ) -> WorkspaceSummary:
        who = user["identity"]
        async with AsyncSession(engine) as s, s.begin():
            await db.lock_account(s, who)
            await check_name(s, who, body.name)
            row = db.new_workspace(
                who, is_default=False, name=body.name, description=body.description
            )
            row.config["model_catalog_minutes"] = body.model_catalog_minutes
            s.add(row)
            actor = await audit.writer(s, who, user["member"])
            audit.record(
                s, actor, "workspace_created", row.id, row.name, workspace_id=row.id
            )
            return await summary(s, row, user["identity"])

    @api.put(
        ROOT + "/{workspace_id}",
        operation_id="updateWorkspace",
        responses={
            404: missing_workspace,
            409: error_response(
                "The workspace changed or the requested name is already in use."
            ),
        },
    )
    async def edit(
        workspace_id: WorkspaceID,
        body: WorkspaceEdit,
        user: Annotated[dict[str, Any], session],
    ) -> WorkspaceSummary:
        async with AsyncSession(engine) as s, s.begin():
            row = await existing(s, user["identity"], workspace_id, body.version)
            await check_name(s, user["identity"], body.name, row.id)
            actor = await audit.writer(s, user["identity"], user["member"])
            audit.record(
                s,
                actor,
                "workspace_updated",
                row.id,
                body.name,
                workspace_id=row.id,
                before=row.name,
                after=body.name,
            )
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
            return await summary(s, row, user["identity"])

    @api.put(
        ROOT + "/{workspace_id}/default",
        operation_id="setDefaultWorkspace",
        responses={
            404: missing_workspace,
            409: error_response(
                "The default workspace changed. Refresh before trying again."
            ),
        },
    )
    async def choose(
        workspace_id: WorkspaceID,
        body: WorkspaceVersion,
        user: Annotated[dict[str, Any], session],
    ) -> WorkspaceSummary:
        async with AsyncSession(engine) as s, s.begin():
            row = await existing(s, user["identity"], workspace_id, body.version)
            if not row.is_default:
                previous = await s.scalar(
                    select(W)
                    .where(col(W.identity) == user["identity"], col(W.is_default))
                    .with_for_update()
                )
                if previous is None:
                    raise HTTPException(
                        409, "Default workspace changed. Refresh and try again."
                    )
                actor = await audit.writer(s, user["identity"], user["member"])
                audit.record(
                    s,
                    actor,
                    "workspace_default",
                    row.id,
                    row.name,
                    workspace_id=row.id,
                    before=previous.name,
                    after=row.name,
                )
                previous.is_default = False
                previous.version += 1
                await s.flush()
                row.is_default = True
                row.version += 1
            return await summary(s, row, user["identity"])

    @api.delete(
        ROOT + "/{workspace_id}",
        operation_id="deleteWorkspace",
        status_code=204,
        responses={
            404: missing_workspace,
            409: error_response(
                "The workspace is still in use, is the default or its name was not confirmed."
            ),
        },
    )
    async def remove(
        workspace_id: WorkspaceID,
        body: WorkspaceDeletion,
        user: Annotated[dict[str, Any], session],
    ) -> None:
        # Serialize with device sign-in. Never orphan an on-disk subscription home.
        guard = subscriptions.lock(workspace_id) if subscriptions else nullcontext()
        async with guard, AsyncSession(engine) as s, s.begin():
            row = await existing(s, user["identity"], workspace_id, body.version)
            await check_deletion(s, row, body.name, subscriptions)
            actor = await audit.writer(s, user["identity"], user["member"])
            audit.record(
                s, actor, "workspace_deleted", row.id, row.name, workspace_id=row.id
            )
            await retain(s, row)
            await s.delete(row)
        await cache.purge(workspace_id)
