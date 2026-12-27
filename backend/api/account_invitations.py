"""Single-use invitations. Public links require a matching verified address."""

import secrets
import time
from typing import Annotated, Any

from api.account_members import (
    FORBIDDEN,
    MISSING,
    NO_STORE,
    ROOT,
    PublicID,
    RoleChange,
    check_grant,
    managed,
)
from api.accounts import AccountRef, account_ref, printable_text
from api.errors import error_response
from config.settings import Strict
from fastapi import FastAPI, HTTPException, Response, params
from identity.access import Role
from pydantic import Field, field_validator
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import audit
from storage import database as db

INVITATION_SECONDS = 7 * 86400
UNAVAILABLE = "This invitation is invalid or has expired."


class InvitationInput(RoleChange):
    email: str | None = Field(
        default=None, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$"
    )

    @field_validator("email", mode="before")
    @classmethod
    def normalize(cls, value: object) -> object:
        # Lowercasing can grow the address. Validate the value we will store.
        return printable_text(value.lower()) if isinstance(value, str) else value


class InvitationInfo(RoleChange):
    id: str
    email: str | None
    created: int
    expires: int


class InvitationSecret(InvitationInfo):
    token: str


class InvitationToken(Strict):
    token: str = Field(min_length=1, max_length=128)


class InvitationLink(Strict):
    invitation_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class InvitationPreview(Strict):
    name: str
    role: Role
    expires: int


async def _lookup(
    s: AsyncSession,
    body: InvitationToken | InvitationLink,
    email: str,
    *,
    lock: bool,
) -> tuple[db.Invitation, db.Organization]:
    query = select(db.Invitation)
    if isinstance(body, InvitationLink):
        # The public ID alone must never reveal an invitation or its team.
        if not email:
            raise HTTPException(404, UNAVAILABLE)
        query = query.where(
            db.Invitation.id == body.invitation_id, db.Invitation.email == email
        )
    else:
        query = query.where(db.Invitation.digest == db.digest(body.token))
    if lock:
        query = query.with_for_update()
    row = (await s.exec(query)).one_or_none()
    if not row or row.expires <= int(time.time()):
        raise HTTPException(404, UNAVAILABLE)
    org = await s.get(db.Organization, row.organization)
    if not org or org.personal:
        raise HTTPException(404, UNAVAILABLE)
    return row, org


def _invitation(row: db.Invitation) -> dict[str, Any]:
    return row.model_dump(include=set(InvitationInfo.model_fields))


def install(api: FastAPI, session: params.Depends, engine: AsyncEngine) -> None:
    path = ROOT + "/{account_id}/invitations"

    @api.get(
        path,
        operation_id="listInvitations",
        responses={403: FORBIDDEN, 404: MISSING},
    )
    async def listing(
        account_id: PublicID,
        response: Response,
        user: Annotated[dict[str, Any], session],
    ) -> list[InvitationInfo]:
        response.headers.update(NO_STORE)
        async with AsyncSession(engine) as s:
            org, _ = await managed(s, user["member"], account_id, lock=False)
            rows = await s.exec(
                select(db.Invitation)
                .where(
                    db.Invitation.organization == org.id,
                    db.Invitation.expires > int(time.time()),
                )
                .order_by(col(db.Invitation.created), col(db.Invitation.id))
            )
            return [InvitationInfo.model_validate(_invitation(row)) for row in rows]

    @api.post(
        path,
        operation_id="createInvitation",
        status_code=201,
        responses={
            403: FORBIDDEN,
            404: MISSING,
        },
    )
    async def create(
        account_id: PublicID,
        body: InvitationInput,
        response: Response,
        user: Annotated[dict[str, Any], session],
    ) -> InvitationSecret:
        response.headers.update(NO_STORE)
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        async with AsyncSession(engine) as s, s.begin():
            org, actor = await managed(s, user["member"], account_id)
            if org.personal:
                raise HTTPException(403, "Create a team to invite people.")
            check_grant(actor, body.role)
            await s.exec(
                delete(db.Invitation).where(
                    col(db.Invitation.organization) == org.id,
                    col(db.Invitation.expires) <= now,
                )
            )
            row = db.Invitation(
                digest=db.digest(token),
                organization=org.id,
                inviter=actor.identity,
                role=body.role,
                email=body.email,
                created=now,
                expires=now + INVITATION_SECONDS,
            )
            s.add(row)
            audit.record(s, actor, "invitation_created", row.id, after=row.role)
            # Only this response contains the token. The database keeps a digest.
            return InvitationSecret.model_validate({**_invitation(row), "token": token})

    @api.delete(
        path + "/{invitation_id}",
        operation_id="revokeInvitation",
        status_code=204,
        responses={403: FORBIDDEN, 404: MISSING},
    )
    async def revoke(
        account_id: PublicID,
        invitation_id: PublicID,
        user: Annotated[dict[str, Any], session],
    ) -> None:
        async with AsyncSession(engine) as s, s.begin():
            org, actor = await managed(s, user["member"], account_id)
            removed = await s.exec(
                delete(db.Invitation)
                .where(
                    col(db.Invitation.organization) == org.id,
                    col(db.Invitation.id) == invitation_id,
                )
                .returning(col(db.Invitation.role))
            )
            role = removed.scalar_one_or_none()
            if role is None:
                raise HTTPException(404, "Invitation not found")
            check_grant(actor, role)
            audit.record(s, actor, "invitation_revoked", invitation_id, before=role)

    @api.get(
        "/api/account/invitations/{invitation_id}",
        operation_id="previewInvitation",
        responses={404: error_response(UNAVAILABLE)},
    )
    async def preview(
        invitation_id: PublicID,
        response: Response,
        user: Annotated[dict[str, Any], session],
    ) -> InvitationPreview:
        response.headers.update(NO_STORE)
        async with AsyncSession(engine) as s:
            email = (user.get("email") or "").lower()
            row, org = await _lookup(
                s, InvitationLink(invitation_id=invitation_id), email, lock=False
            )
            return InvitationPreview.model_validate(
                {"name": org.name, "role": row.role, "expires": row.expires}
            )

    @api.post(
        "/api/account/invitations/accept",
        operation_id="acceptInvitation",
        responses={
            403: error_response("The invitation is for a different email address."),
            404: error_response("The invitation is invalid, used or expired."),
            409: error_response("You already belong to this account."),
        },
    )
    async def accept(
        body: InvitationToken | InvitationLink, user: Annotated[dict[str, Any], session]
    ) -> AccountRef:
        async with AsyncSession(engine) as s, s.begin():
            # Serialize the first membership with the organization creation form.
            await db.lock_account(s, user["member"])
            # Preview never consumes the invitation. Both acceptance paths
            # lock the same row and remove it only after membership succeeds.
            email = (user.get("email") or "").lower()
            row, org = await _lookup(s, body, email, lock=True)
            if row.email and row.email != email:
                raise HTTPException(
                    403, "This invitation is for a different verified email address."
                )
            added = await db.add_member(s, org.id, user["member"], row.role, user)
            if not added:
                raise HTTPException(409, "You already belong to this account.")
            audit.record(
                s, added, "member_joined", added.public_id, added.name, after=row.role
            )
            await s.delete(row)
            return account_ref(org, row.role, user["member"])
