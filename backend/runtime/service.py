"""Authorize each API request before entering its owner's isolated router."""

import asyncio
from collections import OrderedDict

import database as db
import httpx
import intent
from completions import Admission, failure
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, WebSocket
from provider_oauth import credential
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select
from starlette.datastructures import Headers
from token_policy import Meter, Policy


def resolve(engine, headers):
    values = headers.getlist("authorization")
    if len(values) != 1 or not values[0].startswith("Bearer air_"):
        return None
    with Session(engine) as session:
        return session.exec(
            select(db.ApiToken, db.Workspace)
            .join(db.Workspace, db.ApiToken.owner == db.Workspace.id)
            .where(
                db.ApiToken.digest == db.digest(values[0][7:]),
                db.Workspace.identity.is_not(None),
                db.Workspace.registered_at.is_not(None),
                db.Workspace.identity == db.ApiToken.issued_to,
            )
        ).first()


async def deny(scope, receive, send, status, code):
    if scope["type"] == "websocket":
        return await WebSocket(scope, receive, send).close(code=1008)
    await failure(status, code)(scope, receive, send)


class Router:
    def __init__(self, engine, pools=None, transport=None):
        self.engine = engine
        self.pools = pools if pools is not None else {}
        self.transport = transport
        self.apps = OrderedDict()
        self.admissions = {}
        self.active = {}
        self.expiry = {}

    def expire(self, owner):
        self.expiry.pop(owner)
        self.admissions.pop(owner)

    async def __call__(self, scope, receive, send):

        try:
            result = await asyncio.to_thread(resolve, self.engine, Headers(scope=scope))
        except SQLAlchemyError:
            return await deny(scope, receive, send, 503, "configuration_unavailable")
        if not result:
            return await deny(scope, receive, send, 401, "invalid_api_key")
        await self.dispatch(scope, receive, send, *result)

    async def assess(self, token, row, cfg, decision, prompt, *, nested=False):
        path, payload = intent.prepare(cfg, decision, prompt)

        async def direct(scope, receive, send):
            # Both previews and nested decisions use a direct, fully qualified
            # model. Only nested decisions already hold a project slot.
            scope["intent_decision"] = True
            scope["nested_decision"] = nested
            await self.dispatch(scope, receive, send, token, row)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=direct), base_url="http://internal"
        ) as client:
            response = await client.post(path, json=payload)
        if response.status_code != 200:
            error = response.json().get("error", {}).get("code")
            if error in {
                "token_rate_limit",
                "token_budget_exhausted",
                "token_budget_pending",
                "workspace_changed",
                "invalid_api_key",
            }:
                raise HTTPException(response.status_code, error)
            raise HTTPException(response.status_code, "decision_model_unavailable")
        return intent.parse(path, response.json())

    async def dispatch(self, scope, receive, send, token, row):
        from gateway import gateway

        try:
            headers = Headers(scope=scope)

            async def assess(cfg, decision, prompt):
                return await self.assess(token, row, cfg, decision, prompt, nested=True)

            scope["assess"] = assess
            policy = Policy.model_validate(token.policy)
            project = token.project
            if not policy.active() or (
                project != "_personal" and project not in row.config["projects"]
            ):
                return await deny(scope, receive, send, 401, "invalid_api_key")
            if scope["type"] == "websocket" and policy.restricted():
                return await deny(scope, receive, send, 403, "restricted_token")
            scope["token_policy"] = policy
            scope["token_meter"] = Meter(self.engine, token, row.revision)
            current = self.apps.get(row.id)
            if (
                not current
                or current[0] != row.revision
                or current[2] is not self.pools.get(row.id)
            ):
                cfg = db.configuration(row)
                keys = {
                    name: credential(self.engine, row, name) for name in cfg.providers
                }
                app = gateway(
                    cfg,
                    self.pools.get(row.id),
                    self.transport,
                    disabled=row.disabled,
                    keys=keys,
                )
                self.apps[row.id] = (row.revision, app, self.pools.get(row.id))
                if len(self.apps) > 128:
                    self.apps.popitem(last=False)
            else:
                app = current[1]
            self.apps.move_to_end(row.id)
        except (SQLAlchemyError, InvalidToken, OSError, ValueError):
            return await deny(scope, receive, send, 503, "configuration_unavailable")
        scope["router_project"] = project
        if scope["type"] == "websocket":

            async def valid():
                fresh = await asyncio.to_thread(resolve, self.engine, headers)
                return bool(
                    fresh
                    and fresh[0].policy == token.policy
                    and fresh[0].project == project
                    and policy.active()
                    and fresh[1].revision == row.revision
                    and fresh[1].id == row.id
                )

            scope["router_valid"] = valid
        # A rebuilt or evicted gateway may still have open streams. Retain shared
        # capacity through the last response and the entire rolling RPM window.
        owner = row.id
        if owner in self.expiry:
            self.expiry.pop(owner).cancel()
        if owner not in self.admissions:
            self.admissions[owner] = Admission()
        scope["admission"] = self.admissions[owner]
        self.active[owner] = self.active.get(owner, 0) + 1
        try:
            await app(scope, receive, send)
        finally:
            self.active[owner] -= 1
            if not self.active[owner]:
                del self.active[owner]
                self.expiry[owner] = asyncio.get_running_loop().call_later(
                    60, self.expire, owner
                )
