"""Administrative events. Only record public IDs and explicit, safe fields."""

from __future__ import annotations

import secrets
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal

from fastapi import HTTPException
from identity.access import MANAGERS
from sqlmodel import Field, SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

if TYPE_CHECKING:
    from .database import Membership

Action = Literal[
    "personal_created",
    "team_created",
    "account_renamed",
    "ownership_transferred",
    "invitation_created",
    "invitation_revoked",
    "member_joined",
    "member_left",
    "member_role_changed",
    "member_removed",
    "workspace_created",
    "workspace_updated",
    "workspace_default",
    "workspace_deleted",
    "budget_created",
    "budget_updated",
    "budget_deleted",
    "token_created",
    "token_updated",
    "token_revoked",
    "token_rotated",
    "token_paused",
    "token_resumed",
    "provider_saved",
    "provider_removed",
    "cache_defaults_updated",
    "cache_saved",
    "cache_removed",
    "charges_corrected",
    "statement_added",
    "statement_deleted",
    "permissions_updated",
    "alias_saved",
    "alias_deleted",
]


class AuditEvent(SQLModel, table=True):
    # Internal order is never exposed as a cross-organization counter.
    position: int | None = Field(default=None, primary_key=True)
    id: str = Field(default_factory=lambda: secrets.token_hex(16))
    organization: str = Field(foreign_key="organization.id")
    created: int = Field(default_factory=lambda: int(time.time()))
    actor_id: str
    actor: str | None
    action: str
    target_id: str
    label: str | None
    workspace_id: str | None
    before: str | None
    after: str | None


def record(
    s: AsyncSession,
    actor: Membership,
    action: Action,
    target_id: str,
    label: str | None = None,
    *,
    workspace_id: str | None = None,
    before: str | None = None,
    after: str | None = None,
) -> None:
    # Snapshot the actor so the event survives membership and workspace removal.
    s.add(
        AuditEvent(
            organization=actor.organization,
            actor_id=actor.public_id,
            actor=actor.name,
            action=action,
            target_id=target_id,
            label=label,
            workspace_id=workspace_id,
            before=before,
            after=after,
        )
    )


async def writer(
    s: AsyncSession, organization: str, identity: str, *, budget: bool = False
) -> Membership:
    """Recheck the acting member inside the write transaction."""
    from .database import Membership

    member = await s.get(
        Membership, (organization, identity), with_for_update={"read": True}
    )
    if not member or not (
        member.role in MANAGERS or (budget and member.role == "billing")
    ):
        raise HTTPException(403, "Your role does not allow this change.")
    return member


async def workspace(
    s: AsyncSession,
    user: Mapping[str, Any],
    action: Action,
    target_id: str,
    label: str | None = None,
) -> None:
    # Internal maintenance operations have no browser session.
    if "member" in user:
        actor = await writer(s, user["identity"], user["member"])
        record(s, actor, action, target_id, label, workspace_id=user["owner"])
