"""Create a first organization only after the person submits its name."""

from typing import Annotated, Any

from api.account_members import NO_STORE, DisplayName
from api.errors import error_response
from config.settings import Strict
from fastapi import FastAPI, HTTPException, Response, params
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import audit
from storage import database as db

PATH = "/api/onboarding"
ALREADY_JOINED = "You already belong to an organization."


class OnboardingSession(Strict):
    csrf_token: str
    name: str | None
    email: str | None


class FirstOrganization(Strict):
    name: DisplayName


class FirstWorkspace(Strict):
    account_id: str
    workspace_id: str


def install(api: FastAPI, session: params.Depends, engine: AsyncEngine) -> None:
    conflict: dict[int | str, dict[str, Any]] = {409: error_response(ALREADY_JOINED)}

    @api.get(PATH, operation_id="getOnboarding", responses=conflict)
    async def read(
        response: Response, user: Annotated[dict[str, Any], session]
    ) -> OnboardingSession:
        response.headers.update(NO_STORE)
        async with AsyncSession(engine) as s:
            if await db.has_organization(s, user["member"]):
                raise HTTPException(409, ALREADY_JOINED)
        return OnboardingSession(
            csrf_token=user["csrf"], name=user["name"], email=user["email"]
        )

    @api.post(
        PATH, operation_id="createOrganization", status_code=201, responses=conflict
    )
    async def create(
        body: FirstOrganization, user: Annotated[dict[str, Any], session]
    ) -> FirstWorkspace:
        who = user["member"]
        async with AsyncSession(engine) as s, s.begin():
            await db.lock_account(s, who)
            if await db.has_organization(s, who):
                raise HTTPException(409, ALREADY_JOINED)
            org, actor = await db.create_account(
                s, who, name=body.name, personal=False, profile=user
            )
            workspace = db.new_workspace(org.id)
            s.add(workspace)
            audit.record(
                s,
                actor,
                "team_created",
                org.public_id,
                org.name,
                workspace_id=workspace.id,
            )
            return FirstWorkspace(account_id=org.public_id, workspace_id=workspace.id)
