"""Authorize each API request before entering its owner's isolated router."""

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass
from weakref import WeakValueDictionary

import database as db
import httpx
import intent
import timeline
from async_work import compute, decode
from chat_protocol import ProviderRejection, failure
from completions import Admission
from costs import messages as cost_messages
from costs.models import CostBudget
from cryptography.fernet import InvalidToken
from endpoints import Connections
from fastapi import HTTPException, WebSocket
from gateway import gateway
from job_runner import JobRunner
from model_registry.resolve import bindings
from provider_oauth import credential
from sqlalchemy import bindparam, literal_column, text
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from starlette.datastructures import Headers
from token_policy import Meter, Policy

# Keep credentials, the workspace document and rolling token histories out of
# authorization queries, including on cache hits and WebSocket messages.
CATALOG_REVISION = literal_column("(SELECT revision FROM catalogstate)")

AUTHORIZATION = (
    select(
        db.ApiToken.digest,
        db.ApiToken.id,
        db.ApiToken.owner,
        db.ApiToken.policy,
        db.ApiToken.issued_to,
        db.ApiToken.project,
        db.Workspace.revision,
        CATALOG_REVISION.label("catalog_revision"),
        select(CostBudget.id)
        .where(
            CostBudget.identity == db.Workspace.identity,
            (CostBudget.owner == None) | (CostBudget.owner == db.Workspace.id),
            CostBudget.mode == "enforce",
        )
        .exists()
        .label("cost_enforced"),
    )
    .join(db.Workspace, db.ApiToken.owner == db.Workspace.id)
    .where(
        db.Workspace.identity.is_not(None),
        db.Workspace.registered_at.is_not(None),
        db.Workspace.identity == db.ApiToken.issued_to,
    )
)

BY_DIGEST = AUTHORIZATION.where(db.ApiToken.digest == bindparam("digest"))
BY_TOKEN = AUTHORIZATION.where(
    db.ApiToken.id == bindparam("token_id"),
    db.ApiToken.owner == bindparam("owner_id"),
)


@dataclass(frozen=True, slots=True)
class WorkspaceVersion:
    id: str
    revision: int


@dataclass(frozen=True)
class CachedGateway:
    revision: int
    catalog_revision: str
    app: object
    pool: object
    projects: frozenset[str]


async def resolve(engine, headers):
    values = headers.getlist("authorization")
    if len(values) != 1 or not values[0].startswith("Bearer air_"):
        return None
    return await resolve_credential(
        engine,
        BY_DIGEST,
        {"digest": db.digest(values[0][7:])},
    )


async def resolve_job(engine, job):
    return await resolve_workspace_token(engine, job.owner, job.token_id)


async def resolve_workspace_token(engine, owner, token_id):
    return await resolve_credential(
        engine,
        BY_TOKEN,
        {"token_id": token_id, "owner_id": owner},
    )


async def resolve_credential(engine, query, params):
    async with engine.connect() as connection:
        # A single read has its own PostgreSQL snapshot. Avoid a separate
        # BEGIN/ROLLBACK round trip. Admission still locks and rechecks grants.
        await connection.execution_options(isolation_level="AUTOCOMMIT")
        token = (await connection.execute(query, params)).first()
    return (token, WorkspaceVersion(token.owner, token.revision)) if token else None


async def load_configuration(engine, token, row, catalog_revision):
    async with AsyncSession(engine) as session:
        # A catalog publication must never evict contracts between the two reads.
        await session.exec(
            text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        )
        saved = (
            await session.exec(
                select(db.Workspace).where(
                    db.Workspace.id == row.id,
                    db.Workspace.identity == token.issued_to,
                    db.Workspace.registered_at.is_not(None),
                    db.Workspace.revision == row.revision,
                    CATALOG_REVISION == catalog_revision,
                )
            )
        ).first()
        if not saved:
            return None
        registered = await bindings(session, saved, catalog_revision)

    def prepare():
        cfg = db.configuration(saved)
        keys = {name: credential(engine, saved, name) for name in cfg.providers}
        return cfg, saved.disabled, keys, registered

    return await compute(prepare)


async def deny(scope, receive, send, status, code):
    if scope["type"] == "websocket":
        return await WebSocket(scope, receive, send).close(code=1008)
    await failure(status, code)(scope, receive, send)


class Router:
    def __init__(self, engine, pools=None, transport=None, *, background_engine=None):
        self.engine = engine
        self.pools = pools if pools is not None else {}
        self.transport = transport
        self.connections = Connections()
        self.apps = OrderedDict()
        self.build_locks = WeakValueDictionary()
        self.jobs = JobRunner(
            background_engine if background_engine is not None else engine,
            self.dispatch,
            resolve_job,
        )
        self.admissions = {}
        self.active = {}
        self.expiry = {}

    def expire(self, owner):
        self.expiry.pop(owner)
        self.admissions.pop(owner)

    async def __call__(self, scope, receive, send):
        start = time.monotonic()
        try:
            result = await resolve(self.engine, Headers(scope=scope))
        except SQLAlchemyError:
            return await deny(scope, receive, send, 503, "configuration_unavailable")
        finally:
            timeline.mark(scope, "authorization", start)
        if not result:
            return await deny(scope, receive, send, 401, "invalid_api_key")
        await self.dispatch(scope, receive, send, *result)

    async def assess(
        self, token, row, cfg, decision, prompt, *, nested=False, parent=None
    ):
        path, payload = intent.prepare(cfg, decision, prompt)

        result = await self.auxiliary(
            token, row, path, payload, nested, parent, "classifier"
        )
        return intent.parse(path, result)

    async def auxiliary(self, token, row, path, payload, nested, parent, role):
        async def direct(scope, receive, send):
            # Both previews and nested decisions use a direct, fully qualified
            # model. Only nested decisions already hold a project slot.
            scope["intent_decision"] = True
            scope["nested_decision"] = nested
            scope["parent_execution"] = parent
            scope["auxiliary_role"] = role
            await self.dispatch(scope, receive, send, token, row)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=direct), base_url="http://internal"
        ) as client:
            response = await client.post(path, json=payload)
        if response.status_code != 200:
            detail = (await decode(response.content)).get("error", {})
            error = detail.get("code")
            headers = (
                {"Retry-After": response.headers["retry-after"]}
                if "retry-after" in response.headers
                else None
            )
            if error in {"cost_unbounded", "cost_budget_exhausted"}:
                raise cost_messages.Blocked(
                    detail.get("cost_reason"), detail.get("reset_at")
                )
            if error in {
                "token_rate_limit",
                "duplicate_request",
                "auxiliary_cost_unavailable_or_exceeded",
                "route_token_limit",
                "provider_busy",
                "route_busy",
                "token_budget_exhausted",
                "token_budget_pending",
                "workspace_changed",
                "configuration_unavailable",
                "execution_expired",
                "invalid_api_key",
            }:
                raise HTTPException(response.status_code, error, headers=headers)
            raise ProviderRejection(
                response.status_code,
                "evaluator_unavailable"
                if role == "evaluator"
                else "decision_model_unavailable",
                provider_status=detail.get("provider_status"),
                provider_error=detail.get("provider_error"),
                headers=headers,
            )
        return await decode(response.content)

    async def application(self, token, row):
        # Simulations use a workspace token loaded via the ORM.
        catalog_revision = getattr(token, "catalog_revision", None)
        if not catalog_revision:
            async with self.engine.connect() as conn:
                catalog_revision = await conn.scalar(select(CATALOG_REVISION))
        # A cache rebuild must not split simultaneous requests between
        # different decision caches or duplicate catalogue refreshes.
        async with self.build_locks.setdefault(row.id, asyncio.Lock()):
            current = self.apps.get(row.id)
            if (
                current
                and current.revision == row.revision
                and current.catalog_revision == catalog_revision
                and current.pool is self.pools.get(row.id)
            ):
                self.apps.move_to_end(row.id)
                return current
            loaded = await load_configuration(self.engine, token, row, catalog_revision)
            if not loaded:
                return None
            cfg, disabled, keys, registered = loaded
            pool = self.pools.get(row.id)
            app = await compute(
                gateway,
                cfg,
                pool,
                self.transport,
                disabled=disabled,
                keys=keys,
                registered=registered,
            )
            current = CachedGateway(
                row.revision, catalog_revision, app, pool, frozenset(cfg.projects)
            )
            self.apps[row.id] = current
            self.apps.move_to_end(row.id)
            if len(self.apps) > 128:
                self.apps.popitem(last=False)
            return current

    async def dispatch(self, scope, receive, send, token, row):

        try:
            headers = Headers(scope=scope)

            async def assess(cfg, decision, prompt):
                return await self.assess(
                    token,
                    row,
                    cfg,
                    decision,
                    prompt,
                    nested=True,
                    parent=scope.get("execution"),
                )

            async def review(evaluator, messages, answer, parent):
                payload = await compute(intent.review, evaluator, messages, answer)
                result = await self.auxiliary(
                    token,
                    row,
                    "/v1/chat/completions",
                    payload,
                    True,
                    parent,
                    "evaluator",
                )
                return intent.verdict(result)

            scope["review"] = review
            scope["assess"] = assess
            policy = Policy.model_validate(token.policy)
            project = token.project
            if not policy.active():
                return await deny(scope, receive, send, 401, "invalid_api_key")
            if scope["type"] == "websocket" and policy.restricted():
                return await deny(scope, receive, send, 403, "restricted_token")
            scope["token_policy"] = policy
            scope["job_queue"] = self.jobs
            parent = scope.get("parent_execution")
            claim = parent.meter.claim if parent else scope.get("job_claim")
            scope["new_meter"] = lambda: Meter(
                self.engine, token, row.revision, claim=claim
            )
            scope["token_meter"] = scope["new_meter"]()
            current = await self.application(token, row)
            if not current:
                return await deny(scope, receive, send, 409, "workspace_changed")
            if project not in current.projects:
                return await deny(scope, receive, send, 401, "invalid_api_key")
            app = current.app
        except (SQLAlchemyError, InvalidToken, OSError, ValueError):
            return await deny(scope, receive, send, 503, "configuration_unavailable")
        scope["router_project"] = project
        scope["connections"] = self.connections
        if scope["type"] == "websocket":

            async def valid():
                fresh = await resolve(self.engine, headers)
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
