"""Authorize each API request before entering its owner's isolated router."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

import httpx
from caching.config import Cache
from concurrency.async_work import compute, decode
from config.settings import DecisionModel, Evaluator, Settings
from costs import messages as cost_messages
from costs.models import CostBudget
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, WebSocket
from gateway import gateway
from identity.provider_oauth import credential
from identity.token_policy import Meter, Policy
from inference import intent
from inference.completions import Admission
from inference.pool import Pool
from jobs.job_runner import JobRunner
from model_registry.resolve import Binding, bindings
from observability import timeline
from protocols.chat_protocol import ProviderRejection, failure
from providers.endpoints import Connections
from sqlalchemy import Row, Select, bindparam, literal_column
from sqlalchemy import select as select_columns
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.ext.asyncio import AsyncSession as SQLAlchemySession
from sqlalchemy.sql.elements import ColumnClause
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send
from storage import database as db

if TYPE_CHECKING:
    from inference.execution import Execution

# Keep credentials, the workspace document and rolling token histories out of
# authorization queries, including on cache hits and WebSocket messages.
CATALOG_REVISION: ColumnClause[str] = literal_column(
    "(SELECT revision FROM catalogstate)"
)

AUTHORIZATION = (
    select_columns(
        col(db.ApiToken.digest),
        col(db.ApiToken.id),
        col(db.ApiToken.owner),
        col(db.ApiToken.policy),
        col(db.ApiToken.issued_to),
        col(db.ApiToken.project),
        col(db.Workspace.revision),
        col(db.Workspace.cache_config),
        db.attribute(db.AccountProfile.cache_config).label("account_cache"),
        db.attribute(db.AccountProfile.cache_revision).label("account_cache_revision"),
        CATALOG_REVISION.label("catalog_revision"),
        select(CostBudget.id)
        .where(
            CostBudget.identity == db.Workspace.identity,
            col(CostBudget.owner).is_(None) | (CostBudget.owner == db.Workspace.id),
            CostBudget.mode == "enforce",
        )
        .exists()
        .label("cost_enforced"),
    )
    .join(db.Workspace, col(db.ApiToken.owner) == col(db.Workspace.id))
    .outerjoin(
        db.AccountProfile,
        col(db.AccountProfile.identity) == col(db.Workspace.identity),
    )
    .where(
        col(db.Workspace.identity).is_not(None),
        col(db.Workspace.registered_at).is_not(None),
        col(db.Workspace.identity) == col(db.ApiToken.issued_to),
    )
)

BY_DIGEST = AUTHORIZATION.where(col(db.ApiToken.digest) == bindparam("digest"))
BY_TOKEN = AUTHORIZATION.where(
    col(db.ApiToken.id) == bindparam("token_id"),
    col(db.ApiToken.owner) == bindparam("owner_id"),
)


@dataclass(frozen=True, slots=True)
class WorkspaceVersion:
    id: str
    revision: int


@dataclass(frozen=True)
class CachedGateway:
    revision: int
    catalog_revision: str
    app: ASGIApp
    pool: Pool | None
    projects: frozenset[str]


async def resolve(
    engine: AsyncEngine, headers: Headers, *, allow_api_key: bool = False
) -> ResolvedToken | None:
    values = headers.getlist("authorization")
    if allow_api_key:
        values.extend("Bearer " + key for key in headers.getlist("x-api-key"))
    if len(values) != 1 or not values[0].startswith("Bearer air_"):
        return None
    return await resolve_credential(
        engine,
        BY_DIGEST,
        {"digest": db.digest(values[0][7:])},
    )


type ResolvedToken = tuple[Row[Any], WorkspaceVersion]


async def resolve_job(
    engine: AsyncEngine, job: db.InferenceJob
) -> ResolvedToken | None:
    return await resolve_workspace_token(engine, job.owner, job.token_id)


async def resolve_workspace_token(
    engine: AsyncEngine, owner: str, token_id: str
) -> ResolvedToken | None:
    return await resolve_credential(
        engine,
        BY_TOKEN,
        {"token_id": token_id, "owner_id": owner},
    )


async def resolve_credential(
    engine: AsyncEngine, query: Select[*tuple[Any, ...]], params: dict[str, str]
) -> ResolvedToken | None:
    async with engine.connect() as connection:
        # A single read has its own PostgreSQL snapshot. Avoid a separate
        # BEGIN/ROLLBACK round trip. Admission still locks and rechecks grants.
        await connection.execution_options(isolation_level="AUTOCOMMIT")
        token = (await connection.execute(query, params)).first()
    return (token, WorkspaceVersion(token.owner, token.revision)) if token else None


type ProviderKey = str | Callable[[], Awaitable[dict[str, str]]]
type Configuration = tuple[
    Settings, dict[str, list[str]], dict[str, ProviderKey], dict[str, Binding]
]


async def load_configuration(
    engine: AsyncEngine,
    token: db.ApiToken | Row[Any],
    row: db.Workspace | WorkspaceVersion,
    catalog_revision: str,
) -> Configuration | None:
    async with AsyncSession(engine) as session:
        # A catalog publication must never evict contracts between the two reads.
        await SQLAlchemySession.execute(
            session, text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        )
        saved = (
            await session.exec(
                select(db.Workspace).where(
                    db.Workspace.id == row.id,
                    db.Workspace.identity == token.issued_to,
                    col(db.Workspace.registered_at).is_not(None),
                    db.Workspace.revision == row.revision,
                    CATALOG_REVISION == catalog_revision,
                )
            )
        ).first()
        if not saved:
            return None
        registered = await bindings(session, saved, catalog_revision)

    def prepare() -> Configuration:
        cfg = db.configuration(saved)
        keys = {
            name: key
            for name in cfg.providers
            if (key := credential(engine, saved, name)) is not None
        }
        return cfg, saved.disabled, keys, registered

    return await compute(prepare)


async def deny(
    scope: Scope, receive: Receive, send: Send, status: int, code: str
) -> None:
    if scope["type"] == "websocket":
        return await WebSocket(scope, receive, send).close(code=1008)
    await failure(status, code)(scope, receive, send)


class Router:
    def __init__(
        self,
        engine: AsyncEngine,
        pools: dict[str, Pool] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        background_engine: AsyncEngine | None = None,
    ) -> None:
        self.engine = engine
        self.pools = pools if pools is not None else {}
        self.transport = transport
        self.connections = Connections()
        self.cache = Cache()
        self.apps: OrderedDict[str, CachedGateway] = OrderedDict()
        self.build_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self.jobs = JobRunner(
            background_engine if background_engine is not None else engine,
            self.dispatch,
            resolve_job,
        )
        self.admissions: dict[str, Admission] = {}
        self.active: dict[str, int] = {}
        self.expiry: dict[str, asyncio.TimerHandle] = {}

    def expire(self, owner: str) -> None:
        self.expiry.pop(owner)
        self.admissions.pop(owner)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        start = time.monotonic()
        try:
            result = await resolve(
                self.engine,
                Headers(scope=scope),
                allow_api_key=scope["type"] == "http"
                and (
                    scope["path"] in ("/v1/messages", "/v1/messages/count_tokens")
                    or (scope["path"] + "/").startswith("/v1/messages/batches/")
                    or scope["path"].startswith("/v1/models/")
                ),
            )
        except SQLAlchemyError:
            return await deny(scope, receive, send, 503, "configuration_unavailable")
        finally:
            timeline.mark(scope, "authorization", start)
        if not result:
            return await deny(scope, receive, send, 401, "invalid_api_key")
        await self.dispatch(scope, receive, send, *result)

    async def internal_post(
        self,
        token: db.ApiToken | Row[Any],
        row: db.Workspace | WorkspaceVersion,
        path: str,
        payload: bytes | dict[str, Any],
        **context: object,
    ) -> httpx.Response:
        async def direct(scope: Scope, receive: Receive, send: Send) -> None:
            scope.update(context)
            await self.dispatch(scope, receive, send, token, row)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=direct), base_url="http://internal"
        ) as client:
            if isinstance(payload, bytes):
                return await client.post(
                    path, content=payload, headers={"content-type": "application/json"}
                )
            return await client.post(path, json=payload)

    async def auxiliary(
        self,
        token: db.ApiToken | Row[Any],
        row: db.Workspace | WorkspaceVersion,
        path: str,
        payload: dict[str, Any],
        parent: Execution,
        role: str,
    ) -> dict[str, Any]:
        response = await self.internal_post(
            token, row, path, payload, parent_execution=parent, auxiliary_role=role
        )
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
                "alias_token_limit",
                "provider_busy",
                "alias_busy",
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
                (
                    "evaluator_unavailable"
                    if role == "evaluator"
                    else "decision_model_unavailable"
                ),
                provider_status=detail.get("provider_status"),
                provider_error=detail.get("provider_error"),
                headers=headers,
            )
        result: dict[str, Any] = await decode(response.content)
        return result

    async def application(
        self, token: db.ApiToken | Row[Any], row: db.Workspace | WorkspaceVersion
    ) -> CachedGateway | None:
        catalog_revision = getattr(token, "catalog_revision", None)
        if not catalog_revision:
            async with self.engine.connect() as conn:
                catalog_revision = await conn.scalar(select(CATALOG_REVISION))
        if catalog_revision is None:
            return None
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

    async def dispatch(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        token: db.ApiToken | Row[Any],
        row: db.Workspace | WorkspaceVersion,
    ) -> None:

        try:
            headers = Headers(scope=scope)

            async def assess(
                cfg: Settings, decision: DecisionModel, prompt: str, parent: Execution
            ) -> intent.Assessment:
                path, payload = intent.prepare(cfg, decision, prompt)
                result = await self.auxiliary(
                    token, row, path, payload, parent, "classifier"
                )
                return intent.parse(path, result)

            async def review(
                evaluator: Evaluator,
                messages: list[dict[str, Any]],
                answer: dict[str, Any],
                parent: Execution,
            ) -> bool:
                payload = await compute(intent.review, evaluator, messages, answer)
                result = await self.auxiliary(
                    token,
                    row,
                    "/v1/chat/completions",
                    payload,
                    parent,
                    "evaluator",
                )
                return intent.verdict(result)

            async def summarize(payload: bytes, key: str | None) -> httpx.Response:
                from inference.compaction import PATH

                context: dict[str, object] = {"auto_summary": True, "job_dedupe": key}
                if claim:
                    context["job_claim"] = claim
                return await self.internal_post(token, row, PATH, payload, **context)

            scope["summarize"] = summarize
            scope["review"] = review
            scope["assess"] = assess
            policy = Policy.model_validate(token.policy)
            project = token.project
            if not policy.active():
                return await deny(scope, receive, send, 401, "invalid_api_key")
            if (
                scope["type"] == "websocket"
                and policy.restricted()
                and scope["path"] != "/v1/realtime"
            ):
                return await deny(scope, receive, send, 403, "restricted_token")
            scope["token_policy"] = policy
            scope["job_queue"] = self.jobs
            parent = scope.get("parent_execution")
            claim = parent.meter.claim if parent else scope.get("job_claim")
            author = scope.get("playground_author")
            scope["new_meter"] = lambda: Meter(
                self.engine,
                token,
                row.revision,
                claim=claim,
                playground_author=author,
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
        scope["cache_service"] = self.cache
        scope["cache_token"] = token
        if scope["type"] == "websocket":

            async def valid() -> bool:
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
            from caching.runtime import deliver

            await deliver(app, scope, receive, send)
        finally:
            if run := scope.get("execution"):
                run.meter.run = None
            self.active[owner] -= 1
            if not self.active[owner]:
                del self.active[owner]
                self.expiry[owner] = asyncio.get_running_loop().call_later(
                    60, self.expire, owner
                )
