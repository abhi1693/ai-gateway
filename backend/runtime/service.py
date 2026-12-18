"""Authorize each API request before entering its owner's isolated router."""

import asyncio
from collections import OrderedDict

import database as db
from completions import Admission, failure
from cryptography.fernet import InvalidToken
from fastapi import WebSocket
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
        from gateway import gateway

        async def deny(status, code):
            if scope["type"] == "websocket":
                await WebSocket(scope, receive, send).close(code=1008)
            else:
                await failure(status, code)(scope, receive, send)

        headers = Headers(scope=scope)
        try:
            result = await asyncio.to_thread(resolve, self.engine, headers)
            if not result:
                return await deny(401, "invalid_api_key")
            token, row = result
            policy = Policy.model_validate(token.policy)
            project = token.project
            if not policy.active() or (
                project != "_personal" and project not in row.config["projects"]
            ):
                return await deny(401, "invalid_api_key")
            if scope["type"] == "websocket" and policy.restricted():
                return await deny(403, "restricted_token")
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
                    {},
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
            return await deny(503, "configuration_unavailable")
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
