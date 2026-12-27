"""Manage team membership, ownership and account history.

The database calls an account an organization.
"""

from typing import Annotated, Any

from api.accounts import (
    AccountRef,
    account_ref,
    printable_text,
)
from api.errors import OrganizationRequired, error_response
from config.settings import Strict
from fastapi import FastAPI, HTTPException, Path, Query, Response, params
from identity.access import MANAGERS, Role
from pydantic import AfterValidator, Field, StringConstraints
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import audit
from storage import database as db

ROOT = "/api/accounts"
PublicID = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
M = db.Membership
NO_STORE = {"Cache-Control": "no-store"}
DENIED = "Your role does not allow this change."


DisplayName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=80),
    AfterValidator(printable_text),
]


class AccountName(Strict):
    name: DisplayName


class Member(Strict):
    id: str
    name: str | None
    email: str | None
    role: Role
    created: int
    is_self: bool
    is_holder: bool


class Transfer(Strict):
    member_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class RoleChange(Strict):
    role: Role


def _member(row: M, who: str) -> Member:
    return Member.model_validate(
        {
            "id": row.public_id,
            "name": row.name,
            "email": row.email,
            "role": row.role,
            "created": row.created,
            "is_self": row.identity == who,
            "is_holder": row.identity == row.organization,
        }
    )


async def joined(
    s: AsyncSession, who: str, public_id: str, *, lock: bool = False
) -> tuple[db.Organization, M]:
    """Load the caller's membership. A lock serializes changes to the members."""
    query = select(db.Organization).where(
        db.Organization.public_id == public_id,
        col(db.Organization.id).in_(
            select(M.organization).where(col(M.identity) == who)
        ),
    )
    if lock:
        # Accepting an invitation needs only a key share and must not deadlock.
        query = query.with_for_update(key_share=True)
    org = (await s.exec(query)).one_or_none()
    # Read the role after waiting for the lock. It may have changed meanwhile.
    actor = await s.get(M, (org.id, who), populate_existing=True) if org else None
    if org is None or actor is None:
        raise HTTPException(404, "Account not found")
    return org, actor


async def managed(
    s: AsyncSession, who: str, public_id: str, *, lock: bool = True
) -> tuple[db.Organization, M]:
    org, actor = await joined(s, who, public_id, lock=lock)
    if actor.role not in MANAGERS:
        raise HTTPException(403, DENIED)
    return org, actor


def check_grant(actor: M, *roles: str) -> None:
    if actor.role != "owner" and MANAGERS.intersection(roles):
        raise HTTPException(403, "Only an owner can manage owners and admins.")


async def _target(s: AsyncSession, org: db.Organization, member_id: str) -> M:
    row = (
        await s.exec(
            select(M).where(M.organization == org.id, M.public_id == member_id)
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "Member not found")
    return row


async def keep_owner(s: AsyncSession, target: M) -> None:
    """The caller holds the organization lock until the change commits."""
    if target.role != "owner":
        return
    if target.identity == target.organization:
        raise HTTPException(409, "The account holder always stays an owner.")
    other = await s.scalar(
        select(M.public_id)
        .where(
            M.organization == target.organization,
            M.role == "owner",
            M.identity != target.identity,
        )
        .limit(1)
    )
    if not other:
        raise HTTPException(409, "Choose another owner before giving up ownership.")


async def _withdraw(s: AsyncSession, target: M) -> None:
    """Invitations carry the authority of the person who sent them."""
    await s.exec(
        delete(db.Invitation).where(
            col(db.Invitation.organization) == target.organization,
            col(db.Invitation.inviter) == target.identity,
        )
    )


MISSING = error_response("The account or member was not found.")
FORBIDDEN = error_response(DENIED)
OWNER_REQUIRED = error_response("An account must keep at least one owner.")


def _account_routes(api: FastAPI, session: params.Depends, engine: AsyncEngine) -> None:
    @api.post(ROOT, operation_id="createTeam", status_code=201)
    async def create(
        body: AccountName, user: Annotated[dict[str, Any], session]
    ) -> AccountRef:
        async with AsyncSession(engine) as s, s.begin():
            if not await db.has_organization(s, user["member"]):
                raise OrganizationRequired()
            org, actor = await db.create_account(
                s, user["member"], name=body.name, personal=False, profile=user
            )
            audit.record(s, actor, "team_created", org.public_id, org.name)
            s.add(db.new_workspace(org.id))
            return account_ref(org, "owner", user["member"])

    @api.post(
        ROOT + "/{account_id}/transfer",
        operation_id="transferOwnership",
        status_code=204,
        responses={
            403: FORBIDDEN,
            404: MISSING,
            409: error_response("Select a different member."),
        },
    )
    async def transfer(
        account_id: PublicID, body: Transfer, user: Annotated[dict[str, Any], session]
    ) -> None:
        async with AsyncSession(engine) as s, s.begin():
            org, actor = await managed(s, user["member"], account_id)
            if org.personal or actor.role != "owner":
                raise HTTPException(403, "Only a team owner can transfer ownership.")
            target = await _target(s, org, body.member_id)
            if target.identity == actor.identity:
                raise HTTPException(409, "Select a different member.")
            await _withdraw(s, actor)
            if target.role != "owner":
                await _withdraw(s, target)
            audit.record(
                s,
                actor,
                "ownership_transferred",
                target.public_id,
                target.name,
                before=target.role,
                after="owner",
            )
            target.role = "owner"
            actor.role = "admin"

    @api.put(
        ROOT + "/{account_id}",
        operation_id="renameAccount",
        responses={403: FORBIDDEN, 404: MISSING},
    )
    async def rename(
        account_id: PublicID,
        body: AccountName,
        user: Annotated[dict[str, Any], session],
    ) -> AccountRef:
        async with AsyncSession(engine) as s, s.begin():
            org, actor = await managed(s, user["member"], account_id)
            if org.name != body.name:
                audit.record(
                    s,
                    actor,
                    "account_renamed",
                    org.public_id,
                    before=org.name,
                    after=body.name,
                )
                org.name = body.name
            return account_ref(org, actor.role, user["member"])


def _member_routes(api: FastAPI, session: params.Depends, engine: AsyncEngine) -> None:
    path = ROOT + "/{account_id}/members"

    @api.get(path, operation_id="listMembers", responses={404: MISSING})
    async def listing(
        account_id: PublicID,
        response: Response,
        user: Annotated[dict[str, Any], session],
    ) -> list[Member]:
        response.headers.update(NO_STORE)
        async with AsyncSession(engine) as s:
            org, _ = await joined(s, user["member"], account_id)
            rows = await s.exec(
                select(M)
                .where(M.organization == org.id)
                .order_by(col(M.created), col(M.public_id))
            )
            return [_member(row, user["member"]) for row in rows]

    @api.put(
        path + "/{member_id}",
        operation_id="updateMember",
        responses={403: FORBIDDEN, 404: MISSING, 409: OWNER_REQUIRED},
    )
    async def change(
        account_id: PublicID,
        member_id: PublicID,
        body: RoleChange,
        user: Annotated[dict[str, Any], session],
    ) -> Member:
        async with AsyncSession(engine) as s, s.begin():
            org, actor = await managed(s, user["member"], account_id)
            target = await _target(s, org, member_id)
            check_grant(actor, target.role, body.role)
            if body.role != "owner":
                await keep_owner(s, target)
            if body.role != target.role:
                await _withdraw(s, target)
                audit.record(
                    s,
                    actor,
                    "member_role_changed",
                    target.public_id,
                    target.name,
                    before=target.role,
                    after=body.role,
                )
                target.role = body.role
            return _member(target, user["member"])

    @api.delete(
        path + "/{member_id}",
        operation_id="removeMember",
        status_code=204,
        responses={403: FORBIDDEN, 404: MISSING, 409: OWNER_REQUIRED},
    )
    async def remove(
        account_id: PublicID,
        member_id: PublicID,
        user: Annotated[dict[str, Any], session],
    ) -> None:
        async with AsyncSession(engine) as s, s.begin():
            org, actor = await joined(s, user["member"], account_id, lock=True)
            target = await _target(s, org, member_id)
            # Everyone may leave. Removing someone else needs a manager.
            if target.identity != actor.identity:
                if actor.role not in MANAGERS:
                    raise HTTPException(403, DENIED)
                check_grant(actor, target.role)
            await keep_owner(s, target)
            await _withdraw(s, target)
            audit.record(
                s,
                actor,
                (
                    "member_left"
                    if actor.identity == target.identity
                    else "member_removed"
                ),
                target.public_id,
                target.name,
                before=target.role,
            )
            await s.delete(target)


class AuditEntry(Strict):
    id: str
    created: int
    actor_id: str
    actor: str | None
    action: audit.Action
    target_id: str
    label: str | None
    workspace_id: str | None
    before: str | None
    after: str | None


class AuditPage(Strict):
    items: list[AuditEntry]
    next: str | None


def _history(api: FastAPI, session: params.Depends, engine: AsyncEngine) -> None:
    @api.get(
        ROOT + "/{account_id}/audit",
        operation_id="listAuditEvents",
        responses={403: FORBIDDEN, 404: error_response("Account or event not found.")},
    )
    async def listing(
        account_id: PublicID,
        response: Response,
        user: Annotated[dict[str, Any], session],
        before: Annotated[str | None, Query(pattern=r"^[0-9a-f]{32}$")] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
    ) -> AuditPage:
        response.headers.update(NO_STORE)
        event = audit.AuditEvent
        async with AsyncSession(engine) as s:
            org, _ = await managed(s, user["member"], account_id, lock=False)
            query = select(event).where(event.organization == org.id)
            if before:
                cursor = await s.scalar(
                    select(event.position).where(
                        event.organization == org.id, event.id == before
                    )
                )
                if cursor is None:
                    raise HTTPException(404, "Event not found.")
                query = query.where(col(event.position) < cursor)
            rows = (
                await s.exec(
                    query.order_by(col(event.position).desc()).limit(limit + 1)
                )
            ).all()
            items = [
                AuditEntry.model_validate(row, from_attributes=True)
                for row in rows[:limit]
            ]
            return AuditPage(
                items=items, next=items[-1].id if len(rows) > limit else None
            )


def install(api: FastAPI, session: params.Depends, engine: AsyncEngine) -> None:
    _history(api, session, engine)
    _account_routes(api, session, engine)
    _member_routes(api, session, engine)
