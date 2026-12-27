"""PostgreSQL configuration. All mutable routing state is owned by a workspace."""

import asyncio
import hashlib
import json
import logging
import os
import secrets
import select as socket_select
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypedDict, Unpack, overload

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from concurrency.async_work import file_io
from config.settings import (
    AccountDefaults,
    Alias,
    CircuitBreaker,
    DatabaseSettings,
    EncryptionSettings,
    FeatureFlags,
    Name,
    Profile,
    Provider,
    Settings,
)
from cryptography.fernet import Fernet
from identity import token_policy
from pydantic import SecretStr, TypeAdapter
from sqlalchemy import (
    JSON,
    URL,
    Column,
    Connection,
    DateTime,
    delete,
    event,
    func,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.exc import InvalidatePoolError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.pool import ConnectionPoolEntry, PoolProxiedConnection
from sqlmodel import Field, SQLModel, col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar
from storage import audit

if TYPE_CHECKING:
    from api.workspace import FeatureChange, TokenEdit

WORKSPACE_FK = "workspace.id"
ORGANIZATION_FK = "organization.id"


def attribute[T](field: T) -> InstrumentedAttribute[T]:
    # SQLModel annotates mapped attributes with their instance value types.
    if not isinstance(field, InstrumentedAttribute):
        raise TypeError("Expected a mapped attribute")
    return field


UNNAMED = "Personal"


class RegisteredIdentity(SQLModel, table=True):
    """An explicit OIDC registration survives leaving the last organization."""

    identity: str = Field(primary_key=True)


class Organization(SQLModel, table=True):
    """An account: its workspaces, budgets, cache settings and members.

    The API and interface call this an account.
    """

    # Personal accounts reuse the sign-in key. Teams have an independent key.
    id: str = Field(primary_key=True)
    public_id: str = Field(default_factory=lambda: secrets.token_hex(16))
    name: str
    personal: bool
    created: int = Field(default_factory=lambda: int(time.time()))


class Membership(SQLModel, table=True):
    organization: str = Field(
        foreign_key=ORGANIZATION_FK, ondelete="CASCADE", primary_key=True
    )
    identity: str = Field(primary_key=True)
    public_id: str = Field(default_factory=lambda: secrets.token_hex(16))
    role: str
    # Copied from the verified sign-in so other members can recognize them.
    name: str | None = None
    email: str | None = None
    created: int = Field(default_factory=lambda: int(time.time()))


class Invitation(SQLModel, table=True):
    id: str = Field(default_factory=lambda: secrets.token_hex(16), primary_key=True)
    digest: str
    organization: str = Field(foreign_key=ORGANIZATION_FK, ondelete="CASCADE")
    inviter: str
    role: str
    email: str | None = None
    created: int
    expires: int


class RetainedCost(SQLModel, table=True):
    """Hourly and daily totals that outlive a deleted workspace."""

    workspace_id: str = Field(primary_key=True)
    span: int = Field(primary_key=True)
    bucket: int = Field(primary_key=True)
    organization: str = Field(foreign_key=ORGANIZATION_FK)
    workspace_name: str
    deleted: int
    data: list[dict[str, Any]] = Field(sa_column=Column(JSONB, nullable=False))


class WorkspaceAnswer(SQLModel, table=True):
    owner: str = Field(primary_key=True, foreign_key=WORKSPACE_FK, ondelete="CASCADE")


class Workspace(SQLModel, table=True):
    cache_revision: int = 1
    cache_config: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    id: str = Field(primary_key=True)
    # The owning organization. Membership decides which people may use it.
    identity: str | None = Field(default=None, foreign_key=ORGANIZATION_FK)
    name: str = "Default workspace"
    description: str = ""
    is_default: bool = True
    # Editing the display name must not interrupt requests authorized against revision.
    version: int = 1
    registered_at: int | None = None
    revision: int = 1
    config: dict[str, Any] = Field(sa_column=Column(JSON))
    connection_ids: dict[str, str] = Field(
        default_factory=dict, sa_column=Column(JSONB)
    )
    rules: dict[str, dict[str, bool]] = Field(
        default_factory=dict, sa_column=Column(JSON)
    )

    @property
    def disabled(self) -> dict[str, list[str]]:
        return {
            name: [m for m, enabled in rules.items() if not enabled]
            for name, rules in self.rules.items()
        }

    credentials: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))


class OAuthRefresh(SQLModel, table=True):
    owner: str = Field(foreign_key=WORKSPACE_FK, primary_key=True)
    name: str = Field(primary_key=True)
    ticket: str
    expires: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))


class ResetAttempt(SQLModel, table=True):
    owner: str = Field(foreign_key=WORKSPACE_FK, primary_key=True)
    key: str = Field(primary_key=True)
    account: str
    at: int
    outcome: str


class ResetLedger:
    def __init__(self, engine: AsyncEngine, owner: str) -> None:
        self.engine = engine
        self.owner = owner

    async def recent(self) -> set[str]:
        async with AsyncSession(self.engine) as session:
            return set(
                await session.exec(
                    select(ResetAttempt.account).where(
                        ResetAttempt.owner == self.owner,
                        ResetAttempt.at > time.time() - 86400,
                    )
                )
            )

    async def reserve(
        self,
        account: str,
        key: str,
        *,
        meter: token_policy.Meter | None = None,
        reset_at: int | None = None,
    ) -> bool:
        async with AsyncSession(self.engine) as session, session.begin():
            # Lock a stable row even for an account's first attempt. Recheck
            # under the lock so competing workers cannot both spend a credit.
            if meter is not None:
                # Quota refresh may have blocked while the caller's token or
                # grant changed. Authorization locks the owner before the token.
                if meter.owner != self.owner or (await meter.authorized(session))[1]:
                    return False
            else:
                (
                    await session.exec(
                        select(Workspace.id)
                        .where(Workspace.id == self.owner)
                        .with_for_update()
                    )
                ).one()
            now = int(time.time())
            if reset_at is not None and reset_at <= now + 3600:
                return False
            if (
                await session.exec(
                    select(ResetAttempt.key).where(
                        ResetAttempt.owner == self.owner,
                        ResetAttempt.account == account,
                        ResetAttempt.at > now - 86400,
                    )
                )
            ).first() is not None:
                return False
            session.add(
                ResetAttempt(
                    owner=self.owner,
                    key=key,
                    account=account,
                    at=now,
                    outcome="pending",
                )
            )
        return True

    async def finish(self, key: str, outcome: str) -> None:
        async with AsyncSession(self.engine) as session, session.begin():
            attempt = await session.get(ResetAttempt, (self.owner, key))
            if attempt is None:
                raise ValueError("Reset attempt not found")
            attempt.outcome = outcome


class ConnectionUsage(SQLModel, table=True):
    owner: str = Field(foreign_key=WORKSPACE_FK, primary_key=True)
    name: str = Field(primary_key=True)
    activity: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))


class ProviderCircuit(SQLModel, table=True):
    owner: str = Field(foreign_key=WORKSPACE_FK, ondelete="CASCADE", primary_key=True)
    connection: str = Field(primary_key=True)
    model: str = Field(primary_key=True)
    revision: int
    failures: int = 0
    openings: int = 0
    retry_at: float = 0
    probes: dict[str, float] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    reason: str
    updated: float


class SessionPin(SQLModel, table=True):
    digest: str = Field(primary_key=True)
    token_id: str = Field(foreign_key="apitoken.id", ondelete="CASCADE")
    target: str
    expires: float = Field(index=True)


class ApiToken(SQLModel, table=True):
    digest: str = Field(primary_key=True)
    id: str = Field(default_factory=lambda: secrets.token_hex(16))
    owner: str = Field(foreign_key=WORKSPACE_FK)
    policy: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    activity: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    issued_to: str
    label: str
    project: str
    created: int = Field(default_factory=lambda: int(time.time()))


class AccountProfile(SQLModel, table=True):
    cache_revision: int = 1
    cache_config: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    identity: str = Field(primary_key=True)


class Browser(SQLModel, table=True):
    digest: str = Field(primary_key=True)
    expires: int
    data: dict[str, Any] = Field(sa_column=Column(JSON))


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def identity(issuer: str, subject: str) -> str:
    return digest(json.dumps([issuer, subject]))


POOL_SIZE = 5
POOL_OVERFLOW = 10
BACKGROUND_CONNECTIONS = 4


# Bound the time between full health checks even on a continuously busy pool.
PING_INTERVAL = 0.1


def _socket_pending(fileno: Callable[[], int]) -> bool:
    # Pending input may be a server shutdown, EOF or a harmless notice.
    # Let the driver inspect it without consuming any data here.
    try:
        return bool(socket_select.select([fileno()], [], [], 0)[0])
    except (ValueError, OSError):
        # A descriptor outside select's range still needs a full ping.
        return True


def check_connections(engine: AsyncEngine) -> None:
    """Probe idle or suspect psycopg connections before handing them to callers."""
    dialect = engine.dialect

    @event.listens_for(engine.sync_engine, "checkout")
    def checkout(
        connection: DBAPIConnection,
        record: ConnectionPoolEntry,
        proxy: PoolProxiedConnection,
    ) -> None:
        driver = record.driver_connection
        if driver is None or driver.closed or driver.broken:
            raise InvalidatePoolError()
        now = time.monotonic()
        # SQLAlchemy clears info when replacing the physical connection.
        last = record.info.setdefault("last_ping", now)
        if now - last < PING_INTERVAL and not _socket_pending(driver.fileno):
            return
        try:
            if not dialect.do_ping(connection):
                raise InvalidatePoolError()
        except dialect.loaded_dbapi.Error as error:
            if not dialect.is_disconnect(error, connection, None):
                raise
            raise InvalidatePoolError() from error
        record.info["last_ping"] = time.monotonic()


def engine(
    *, pool_size: int = POOL_SIZE, max_overflow: int = POOL_OVERFLOW
) -> AsyncEngine:
    env = DatabaseSettings.from_env()
    pool = create_async_engine(
        URL.create(
            "postgresql+psycopg",
            password=env.db_password.get_secret_value(),
            host=env.pghost,
            port=env.pgport,
            username=env.pguser,
            database=env.pgdatabase,
        ),
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=4,
        hide_parameters=True,
        connect_args={"connect_timeout": 4, "options": "-c statement_timeout=5000"},
    )
    check_connections(pool)
    return pool


def migration_config() -> Config:
    migration = Config()
    migration.set_main_option(
        "script_location",
        os.environ.get(
            "MIGRATIONS_DIRECTORY",
            str(Path(__file__).resolve().parents[1] / "migrations"),
        ),
    )
    return migration


@cache
def expected_heads() -> frozenset[str]:
    # The migration files are immutable within the running image.
    return frozenset(ScriptDirectory.from_config(migration_config()).get_heads())


async def require_current(db: AsyncEngine) -> None:
    expected = await file_io(expected_heads)
    async with db.connect() as conn:
        installed = await conn.run_sync(
            lambda connection: MigrationContext.configure(
                connection
            ).get_current_heads()
        )
        if not expected or set(installed) != expected:
            raise RuntimeError(
                "Database migrations required. Run the migrate service before the router."
            )


@overload
async def wait_current(engine: AsyncEngine, *, load: None = None) -> None: ...
@overload
async def wait_current[T](
    engine: AsyncEngine, *, load: Callable[[AsyncEngine], Awaitable[T]]
) -> T: ...
async def wait_current[T](
    engine: AsyncEngine, *, load: Callable[[AsyncEngine], Awaitable[T]] | None = None
) -> T | None:
    """Retry connection failures with capped backoff. A schema mismatch is fatal."""
    log = logging.getLogger("database")
    delay = 1
    while True:
        try:
            await require_current(engine)
            result = await load(engine) if load else None
        except (OperationalError, PoolTimeout) as exc:
            log.warning(
                "Waiting for PostgreSQL error=%s retry_seconds=%s",
                type(exc).__name__,
                delay,
            )
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)
        else:
            if delay > 1:
                log.info("PostgreSQL connection restored")
            return result


async def bootstrap(db: AsyncEngine) -> None:
    from model_registry.store import install

    def upgrade(connection: Connection) -> None:
        migration = migration_config()
        migration.attributes["connection"] = connection
        command.upgrade(migration, "head")

    async with db.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(168435887)"))
        await conn.run_sync(upgrade)
        await install(conn)


async def worker_configs(engine: AsyncEngine) -> dict[str, Settings]:
    async with AsyncSession(engine) as session:
        rows = await session.exec(
            select(Workspace)
            .where(
                col(Workspace.identity).is_not(None),
                col(Workspace.registered_at).is_not(None),
            )
            .order_by(Workspace.id)
        )
        return {
            row.id: configuration(row) for row in rows if row.config.get("accounts")
        }


def personal(config: dict[str, Any]) -> dict[str, list[str]]:
    return {
        "providers": list(config["providers"])
        + (["codex"] if config["accounts"] else []),
    }


def configuration(row: Workspace) -> Settings:
    raw = dict(row.config)
    raw["projects"] = {**raw["projects"], "_personal": personal(raw)}
    return Settings.model_validate(raw)


async def lock_account(s: AsyncSession, who: str) -> None:
    # Serialize registration and workspace lifecycle changes across API processes.
    await s.scalar(
        text("SELECT pg_advisory_xact_lock(:key)"), params={"key": int(who[:15], 16)}
    )


class WorkspaceMetadata(TypedDict, total=False):
    name: str
    description: str
    is_default: bool


def new_workspace(who: str, **metadata: Unpack[WorkspaceMetadata]) -> Workspace:
    return Workspace(
        id=secrets.token_hex(16),
        identity=who,
        registered_at=int(time.time()),
        config={"providers": {}, "projects": {}, "accounts": {}, "auto_reset": False},
        **metadata,
    )


async def add_member(
    s: AsyncSession,
    organization: str,
    who: str,
    role: str,
    profile: Mapping[str, Any] | None = None,
) -> Membership | None:
    """Return the new membership, or None if already joined."""
    profile = profile or {}
    added = await s.exec(
        insert(Membership)
        .values(
            organization=organization,
            identity=who,
            public_id=secrets.token_hex(16),
            role=role,
            name=profile.get("name"),
            email=profile.get("email"),
            created=int(time.time()),
        )
        .on_conflict_do_nothing(index_elements=["organization", "identity"])
        .returning(Membership)
    )
    return added.scalar_one_or_none()


async def create_account(
    s: AsyncSession,
    who: str,
    *,
    name: str = UNNAMED,
    personal: bool = True,
    profile: Mapping[str, Any] | None = None,
) -> tuple[Organization, Membership]:
    """Only personal organizations share their key with the founding member."""
    org = Organization(
        id=who if personal else secrets.token_hex(32), name=name, personal=personal
    )
    s.add(org)
    await s.flush()
    actor = await add_member(s, org.id, who, "owner", profile)
    if actor is None:
        raise RuntimeError("Could not assign the founding owner.")
    return org, actor


async def remember_member(
    s: AsyncSession, who: str, profile: Mapping[str, Any]
) -> None:
    """Show other members the name and email from the latest sign-in."""
    await s.exec(
        update(Membership)
        .where(col(Membership.identity) == who)
        .values(name=profile.get("name"), email=profile.get("email"))
    )


def owned_workspaces(who: str) -> SelectOfScalar[str]:
    return select(Workspace.id).where(
        Workspace.identity == who, col(Workspace.registered_at).is_not(None)
    )


class WorkspaceMissing(ValueError):
    """The workspace was removed between session validation and this read."""


async def require_workspace(
    session: AsyncSession, owner: str, *, lock: bool = False
) -> Workspace:
    row = await session.get(Workspace, owner, with_for_update=lock)
    if row is None:
        raise WorkspaceMissing("Workspace not found")
    return row


async def has_organization(s: AsyncSession, who: str) -> bool:
    return (
        await s.scalar(
            select(Membership.organization).where(Membership.identity == who).limit(1)
        )
        is not None
    )


type LoginState = Literal["unknown", "onboarding", "active"]


async def login_state(s: AsyncSession, who: str, *, register: bool) -> LoginState:
    """Distinguish an unfinished registration from an unknown OIDC identity."""
    await lock_account(s, who)
    if register:
        await s.exec(
            insert(RegisteredIdentity).values(identity=who).on_conflict_do_nothing()
        )
        # An operator may have provisioned a workspace before registration.
        await s.exec(
            update(Workspace)
            .where(
                col(Workspace.identity) == who,
                col(Workspace.is_default),
                col(Workspace.registered_at).is_(None),
            )
            .values(registered_at=int(time.time()))
        )
    accessible = await s.scalar(
        select(Membership.organization)
        .join(Workspace, col(Workspace.identity) == col(Membership.organization))
        .where(Membership.identity == who, col(Workspace.registered_at).is_not(None))
        .limit(1)
    )
    if accessible:
        return "active"
    if register or await s.get(RegisteredIdentity, who) is not None:
        return "onboarding"
    return "unknown"


def cipher() -> Fernet:
    return Fernet(
        EncryptionSettings.from_env().credential_encryption_key.get_secret_value()
    )


def account_key(owner: str, name: str, profile: Profile) -> SecretStr:
    if profile.auth != "api" or not profile.encrypted_key:
        raise ValueError("Workspace account has no saved API key")
    binding = json.loads(cipher().decrypt(profile.encrypted_key))
    if binding[:3] != ["codex", owner, name]:
        raise ValueError("Invalid account key binding")
    return SecretStr(binding[3])


def set_account(row: Workspace, name: str, key: str | None = None) -> None:
    TypeAdapter(Name).validate_python(name)
    profile: dict[str, Any] = {"auth": "chatgpt"}
    if caps := row.config["accounts"].get(name, {}).get("quota_caps"):
        profile["quota_caps"] = caps
    if tracking := row.config["accounts"].get(name, {}).get("quota_tracking"):
        profile["quota_tracking"] = tracking
    if key is not None:
        if not key or not key.isascii() or not key.isprintable() or " " in key:
            raise ValueError("Invalid account key")
        profile = {
            "auth": "api",
            "encrypted_key": cipher()
            .encrypt(json.dumps(["codex", row.id, name, key]).encode())
            .decode(),
        }
    row.config = {**row.config, "accounts": {**row.config["accounts"], name: profile}}


def seal(owner: str, name: str, url: str, key: str | dict[str, Any]) -> str:
    return cipher().encrypt(json.dumps([owner, name, url, key]).encode()).decode()


def read_key(row: Workspace, name: str) -> str | dict[str, Any] | None:
    if name in row.credentials:
        owner, provider, url, key = json.loads(cipher().decrypt(row.credentials[name]))
        if (owner, provider, url) != (
            row.id,
            name,
            row.config["providers"][name]["base_url"],
        ):
            raise ValueError("Invalid credential binding")
        if not isinstance(key, (str, dict)):
            raise ValueError("Invalid provider key")
        return key
    return None


async def describe(s: AsyncSession, row: Workspace) -> dict[str, Any]:
    from inference import circuits

    return {
        "circuits": await circuits.describe(s, row.id, row.revision),
        "owner": row.id,
        "revision": row.revision,
        "connection_ids": row.connection_ids,
        "providers": {
            name: {
                "base_url": provider["base_url"],
                "provider_id": provider.get("provider_id"),
                "video_generation": (
                    provider.get("video_generation", False)
                    if Provider.model_validate(provider).video_available
                    else None
                ),
                "concurrency": provider["concurrency"],
                "token_field": provider["token_field"],
                "has_key": name in row.credentials and not provider.get("oauth"),
                "oauth": provider.get("oauth"),
            }
            for name, provider in row.config["providers"].items()
        },
        "codex": bool(row.config["accounts"]),
        "quota_tracking": {
            name: profile["quota_tracking"]
            for name, profile in row.config["accounts"].items()
            if profile.get("quota_tracking")
        },
        "quota_caps": {
            name: profile.get("quota_caps", {})
            for name, profile in row.config["accounts"].items()
            if profile.get("auth", "chatgpt") == "chatgpt"
        },
        "subscriptions": [
            name
            for name, profile in row.config["accounts"].items()
            if profile.get("home_id")
        ],
        "managed_accounts": [
            name
            for name, profile in row.config["accounts"].items()
            if not profile.get("home_id")
        ],
        "disabled": row.disabled,
        "aliases": row.config.get("aliases", {}),
        "features": row.config.get("features", {}),
        "rules": row.rules,
        "projects": {k: v["providers"] for k, v in row.config["projects"].items()},
        "pins": {
            k: v["pin"] for k, v in row.config["projects"].items() if v.get("pin")
        },
        "native_projects": [
            name for name, p in row.config["projects"].items() if p["codex"]
        ],
        "tokens": [
            token_policy.describe(t)
            for t in await s.exec(select(ApiToken).where(ApiToken.owner == row.id))
        ],
    }


async def issue(
    db: AsyncEngine,
    user: Mapping[str, Any],
    label: str,
    project: str,
    policy: token_policy.Policy | None = None,
) -> dict[str, str]:
    """Only a session established by the OIDC callback can mint credentials."""
    async with AsyncSession(db) as s, s.begin():
        row = await s.get(Workspace, user["owner"], with_for_update=True)
        if (
            not row
            or row.registered_at is None
            or not row.identity
            or row.identity != user.get("identity")
        ):
            raise ValueError("Verified owner required")
        if project != "_personal" and project not in row.config["projects"]:
            raise ValueError("Unknown project")
        if not label.strip() or len(label) > 100:
            raise ValueError("Invalid token name")
        policy = policy or token_policy.Policy()
        policy.validate_access(configuration(row), project)
        value = "air_" + secrets.token_urlsafe(36)
        token = ApiToken(
            owner=row.id,
            issued_to=row.identity,
            label=label.strip(),
            policy=policy.model_dump(),
            project=project,
            digest=digest(value),
        )
        s.add(token)
        await audit.workspace(s, user, "token_created", token.id, token.label)
        return {"token": value, "id": token.id}


def set_video(raw: dict[str, Any], name: str, enabled: bool) -> None:
    provider = raw["providers"].get(name)
    if not provider or not Provider.model_validate(provider).video_available:
        raise ValueError("Video unavailable for this connection")
    provider["video_generation"] = enabled


def set_preferences(
    raw: dict[str, Any], name: str, preferences: AccountDefaults
) -> None:
    set_features(raw, name, preferences.flags)
    if preferences.circuit_breaker is not None:
        set_breaker(raw, name, preferences.circuit_breaker)


def set_breaker(raw: dict[str, Any], name: str, breaker: CircuitBreaker) -> None:
    raw.setdefault("features", {}).setdefault(name, {})[
        "circuit_breaker"
    ] = breaker.model_dump()


def set_features(
    raw: dict[str, Any], name: str, change: FeatureFlags, model: str | None = None
) -> None:
    from providers.base import model_id

    features = raw.setdefault("features", {})
    policy = features.setdefault(name, {})
    flags = change.model_dump(exclude_none=True)
    target, key = policy, "defaults"
    if model is not None:
        target, key = (
            policy.setdefault("models", {}),
            model_id(model),
        )
    if flags:
        target[key] = flags
    else:
        target.pop(key, None)
    if not policy.get("models"):
        policy.pop("models", None)
    if not policy:
        features.pop(name)


def _provider_draft(
    provider: Provider | dict[str, Any] | None,
    old: dict[str, Any],
    method: str | None,
    key: str | None,
    has_key: bool,
) -> Provider:
    item = Provider.model_validate(provider)
    if item.oauth or old.get("oauth"):
        raise ValueError("Use OAuth to reconnect")
    if method and old:
        if old["provider_id"] != item.provider_id:
            raise ValueError("Provider cannot be changed")
        if old["base_url"] != item.base_url and method == "api_key" and not key:
            raise ConnectionConflict(
                "Enter a new API key when changing the API base URL."
            )
        item.token_field = old["token_field"]
    if method == "api_key" and not key and not has_key:
        raise ValueError("API key required")
    return item


def _video_defaults(item: Provider, old: dict[str, Any]) -> None:
    if item.video_available:
        if not old:
            item.video_generation = True
        elif old.get("base_url") == item.base_url:
            item.video_generation = old.get("video_generation", False)


async def store_provider(
    s: AsyncSession,
    row: Workspace,
    raw: dict[str, Any],
    name: str,
    provider: Provider | dict[str, Any] | None,
    method: str | None,
    key: str | None,
) -> None:
    """Apply an API-key or keyless draft to the locked workspace."""
    providers = raw["providers"]
    old = providers.get(name, {})
    creds = dict(row.credentials)
    item = _provider_draft(provider, old, method, key, name in creds)
    if item.base_url != old.get("base_url") or key is not None:
        creds.pop(name, None)
        await clear_quota(s, row.id, name)
    if key:
        if (
            not item.base_url.startswith("https://")
            or not key.isascii()
            or not key.isprintable()
            or " " in key
        ):
            raise ValueError("Invalid provider credential")
        creds[name] = seal(row.id, name, item.base_url, key)
    _video_defaults(item, old)
    providers[name] = item.model_dump()
    row.credentials = creds


def validate_cache_reference(row: Workspace, alias: Alias) -> None:
    connection = alias.cache.response.connection_id
    if connection is None:
        return
    config = row.cache_config or {}
    if (
        config.get("local_removed")
        if connection == "local"
        else connection not in config.get("connections", {})
    ):
        raise ConnectionConflict(
            "Cache unavailable. Choose another cache before saving."
        )


async def _delete_alias(
    s: AsyncSession, owner: str, aliases: dict[str, dict[str, Any]], name: str
) -> None:
    if any(
        t.get("alias") == name for other in aliases.values() for t in other["targets"]
    ):
        raise ConnectionConflict(
            "Remove this target from the aliases that use it first."
        )
    del aliases[name]
    await s.exec(
        delete(AliasRotation).where(
            col(AliasRotation.owner) == owner, col(AliasRotation.name) == name
        )
    )
    # A new policy with a recycled name must not inherit token grants.
    for token in await s.exec(
        select(ApiToken).where(ApiToken.owner == owner).with_for_update()
    ):
        allowed = token.policy.get("aliases")
        if allowed and name in allowed:
            token.policy = {
                **token.policy,
                "aliases": [key for key in allowed if key != name],
            }
    await s.exec(
        delete(AliasVersion).where(
            col(AliasVersion.owner) == owner, col(AliasVersion.name) == name
        )
    )


async def _save_alias(
    s: AsyncSession,
    row: Workspace,
    aliases: dict[str, dict[str, Any]],
    name: str,
    alias: Alias,
) -> None:
    owner = row.id
    versions = (
        await s.exec(
            select(AliasVersion)
            .where(col(AliasVersion.owner) == owner, col(AliasVersion.name) == name)
            .order_by(col(AliasVersion.revision).desc())
        )
    ).all()
    if name in aliases and (not versions or versions[0].data != aliases[name]):
        s.add(
            AliasVersion(
                owner=owner,
                name=name,
                revision=row.revision,
                data=aliases[name],
            )
        )
    validate_cache_reference(row, alias)
    aliases[name] = alias.model_dump()
    s.add(
        AliasVersion(
            owner=owner,
            name=name,
            revision=row.revision + 1,
            data=aliases[name],
        )
    )
    for old in versions[18:]:
        await s.delete(old)


def _set_provider_projects(
    raw: dict[str, Any], name: str, projects: Sequence[str]
) -> None:
    selected = set(projects)
    if selected - raw["projects"].keys():
        raise ValueError("Unknown project")
    for project, options in raw["projects"].items():
        allowed = options["providers"]
        if project in selected and name not in allowed:
            allowed.append(name)
        elif project not in selected and name in allowed:
            allowed.remove(name)


async def _remove_provider(
    s: AsyncSession, row: Workspace, raw: dict[str, Any], name: str
) -> None:
    check_unused(raw, name)
    await adjust_grants(s, row.id, "provider/" + name)
    del raw["providers"][name]
    raw.get("features", {}).pop(name, None)
    row.credentials = {k: v for k, v in row.credentials.items() if k != name}
    row.rules = {k: v for k, v in row.rules.items() if k != name}
    _set_provider_projects(raw, name, ())


def _connection_options(
    raw: dict[str, Any],
    name: str,
    defaults: FeatureFlags | None,
    video_generation: bool | None,
    circuit_breaker: CircuitBreaker | None,
    *,
    model: str | None = None,
) -> None:
    if video_generation is not None:
        if model is not None:
            raise ValueError("Video is an account setting")
        set_video(raw, name, video_generation)
    if defaults is not None:
        set_features(raw, name, defaults, model)
    if circuit_breaker is not None:
        if model is not None:
            raise ValueError("Circuit breakers are an account setting")
        set_breaker(raw, name, circuit_breaker)


async def _mutate_token(
    s: AsyncSession, owner: str, action: str, identifier: str, label: str
) -> dict[str, str | bool]:
    token = (
        await s.exec(
            select(ApiToken).where(ApiToken.owner == owner, ApiToken.id == identifier)
        )
    ).first()
    if not token:
        raise ValueError("Token not found")
    if action == "rename":
        if not label.strip() or len(label) > 100:
            raise ValueError("Invalid token name")
        token.label = label.strip()
        return {"id": token.id}
    from storage.job_store import cancel_pending

    await cancel_pending(s, owner, token.id)
    await s.delete(token)
    return {"revoked": True}


def _check_revision(row: Workspace, revision: int | None) -> None:
    if revision != row.revision:
        raise ConnectionConflict("Workspace changed. Reload before saving.")


class WorkspaceChanges(TypedDict, total=False):
    label: str
    model: str
    provider: Provider | dict[str, Any] | None
    key: str | None
    method: str | None
    projects: Sequence[str] | None
    quota_caps: dict[str, int] | None
    quota_tracking: dict[str, int] | None
    feature_change: "FeatureChange | None"
    alias: Alias | None
    defaults: FeatureFlags | None
    video_generation: bool | None
    circuit_breaker: CircuitBreaker | None
    revision: int | None


async def _change_alias(
    s: AsyncSession,
    row: Workspace,
    raw: dict[str, Any],
    name: str,
    action: str,
    changes: WorkspaceChanges,
) -> None:
    _check_revision(row, changes.get("revision"))
    aliases = raw.setdefault("aliases", {})
    if (name in aliases) == (action == "create_alias"):
        raise ConnectionConflict("Alias already exists or no longer available.")
    if action == "delete_alias":
        await _delete_alias(s, row.id, aliases, name)
        return
    alias = changes.get("alias")
    if alias is None:
        raise ValueError("Alias required")
    await _save_alias(s, row, aliases, name, alias)


def _change_quota(
    row: Workspace, raw: dict[str, Any], name: str, changes: WorkspaceChanges
) -> None:
    _check_revision(row, changes.get("revision"))
    profile = raw["accounts"].get(name)
    if profile is None or profile.get("auth", "chatgpt") != "chatgpt":
        raise ValueError("Subscription required")
    profile["quota_caps"] = changes.get("quota_caps")
    profile["quota_tracking"] = changes.get("quota_tracking") or {}


def _change_permissions(
    row: Workspace,
    raw: dict[str, Any],
    name: str,
    action: str,
    changes: WorkspaceChanges,
) -> None:
    from providers.base import model_id

    if name not in raw["providers"] and name not in raw["accounts"]:
        raise ValueError("Unknown provider")
    if action == "features":
        feature_change = changes.get("feature_change")
        if feature_change is None:
            raise ValueError("Feature change required")
        _check_revision(row, feature_change.revision)
        _connection_options(
            raw,
            name,
            feature_change.flags,
            feature_change.video_generation,
            feature_change.circuit_breaker,
            model=feature_change.model,
        )
        return
    model = changes.get("model", "")
    model_id(model)
    rules = dict(row.rules.get(name, {}))
    if action == "reset":
        rules.pop(model, None)
    else:
        rules[model] = action == "enable"
    row.rules = {**row.rules, name: rules}


async def _change_provider(
    s: AsyncSession,
    row: Workspace,
    raw: dict[str, Any],
    name: str,
    action: str,
    changes: WorkspaceChanges,
) -> None:
    providers = raw["providers"]
    creating = action == "add"
    if name == "codex" or (name in providers) == creating:
        raise ValueError("Provider conflict")
    if creating and name in raw["accounts"]:
        raise ValueError("Connection name already in use")
    if action == "remove":
        await _remove_provider(s, row, raw, name)
        return
    options = (
        changes.get("defaults"),
        changes.get("video_generation"),
        changes.get("circuit_breaker"),
    )
    revision = changes.get("revision")
    if revision is not None or any(value is not None for value in options):
        _check_revision(row, revision)
    await store_provider(
        s,
        row,
        raw,
        name,
        changes.get("provider"),
        changes.get("method"),
        changes.get("key"),
    )
    _connection_options(raw, name, *options)
    projects = changes.get("projects")
    if projects is not None:
        _set_provider_projects(raw, name, projects)


_AUDIT_ACTIONS: dict[str, audit.Action] = {
    "rename": "token_updated",
    "revoke": "token_revoked",
    "create_alias": "alias_saved",
    "update_alias": "alias_saved",
    "delete_alias": "alias_deleted",
    "add": "provider_saved",
    "update": "provider_saved",
    "remove": "provider_removed",
}


async def _audit_change(
    s: AsyncSession,
    row: Workspace,
    user: Mapping[str, Any],
    action: str,
    name: str,
    token_label: str | None,
) -> None:
    if row.identity != user["identity"] or row.id != user["owner"]:
        raise WorkspaceMissing("Workspace not found")
    event = _AUDIT_ACTIONS.get(action, "permissions_updated")
    label = token_label if action in ("rename", "revoke") else name
    await audit.workspace(s, user, event, name, label)


async def mutate(
    db: AsyncEngine,
    owner: str,
    action: str,
    *,
    user: Mapping[str, Any] | None = None,
    include_profiles: bool = False,
    name: str = "",
    **changes: Unpack[WorkspaceChanges],
) -> dict[str, Any]:
    """Validate and commit one locked workspace operation in a single transaction."""
    async with AsyncSession(db) as s, s.begin():
        row = await require_workspace(s, owner, lock=True)
        if action == "show":
            data = await describe(s, row)
            if include_profiles:
                from model_registry.store import provider_profiles

                data["provider_profiles"] = await provider_profiles(s)
            return data
        if user is not None:
            await _audit_change(s, row, user, action, name, changes.get("label"))
        if action in ("rename", "revoke"):
            return await _mutate_token(s, owner, action, name, changes.get("label", ""))
        raw = json.loads(json.dumps(row.config))
        TypeAdapter(Name).validate_python(name)
        if action in ("create_alias", "update_alias", "delete_alias"):
            await _change_alias(s, row, raw, name, action, changes)
        elif action == "quota_caps":
            _change_quota(row, raw, name, changes)
        elif action in ("enable_video", "disable_video"):
            _check_revision(row, changes.get("revision"))
            set_video(raw, name, action == "enable_video")
        elif action in ("features", "enable", "disable", "reset"):
            _change_permissions(row, raw, name, action, changes)
        elif action in ("add", "update", "remove"):
            await _change_provider(s, row, raw, name, action, changes)
        else:
            raise ValueError("Unknown action")
        row.config = raw
        configuration(row)
        row.revision += 1
        return {"revision": row.revision}


class ConnectionConflict(ValueError):
    pass


def check_unused(raw: dict[str, Any], name: str) -> None:
    if any(
        any(t.get("connection") == name for t in r["targets"])
        or any(
            (r.get(role) or {}).get("connection") == name
            for role in ("decision", "evaluator")
        )
        for r in raw.get("aliases", {}).values()
    ):
        raise ConnectionConflict("Remove this connection from its aliases first.")


async def _move_provider(
    session: AsyncSession,
    row: Workspace,
    raw: dict[str, Any],
    name: str,
    replacement: str,
) -> None:
    providers = raw["providers"]
    if providers[name].get("oauth") and await session.scalar(
        select(OAuthRefresh.name).where(
            OAuthRefresh.owner == row.id,
            OAuthRefresh.name == name,
            OAuthRefresh.expires > func.clock_timestamp(),
        )
    ):
        raise ConnectionConflict("Provider credentials are refreshing. Try again.")
    key = read_key(row, name)
    if key is not None:
        creds = dict(row.credentials)
        del creds[name]
        creds[replacement] = seal(row.id, replacement, providers[name]["base_url"], key)
        row.credentials = creds
    providers[replacement] = providers.pop(name)
    for project in raw["projects"].values():
        project["providers"] = [
            replacement if p == name else p for p in project["providers"]
        ]


def _move_permissions(
    row: Workspace, raw: dict[str, Any], name: str, replacement: str
) -> None:
    features = raw.get("features", {})
    if name in features:
        features[replacement] = features.pop(name)
    if name in row.rules:
        rules = dict(row.rules)
        rules[replacement] = rules.pop(name)
        row.rules = rules
    for alias in raw.get("aliases", {}).values():
        for role in ("decision", "evaluator"):
            if (alias.get(role) or {}).get("connection") == name:
                alias[role]["connection"] = replacement
        for target in alias["targets"]:
            if target.get("connection") == name:
                target["connection"] = replacement


async def move_connection(
    session: AsyncSession,
    row: Workspace,
    raw: dict[str, Any],
    name: str,
    replacement: str,
    subscription: bool,
) -> None:
    """Move a routing name and all its references within the caller's transaction."""
    accounts, providers = raw["accounts"], raw["providers"]
    if replacement in accounts or replacement in providers or replacement == "codex":
        raise ConnectionConflict("Choose a unique name. The name codex is reserved.")
    if subscription:
        accounts[replacement] = accounts.pop(name)
        for project in raw["projects"].values():
            if project.get("pin") == name:
                project["pin"] = replacement
    else:
        await _move_provider(session, row, raw, name, replacement)
    _move_permissions(row, raw, name, replacement)
    prefix = "codex/" if subscription else "provider/"
    await adjust_grants(session, row.id, prefix + name, prefix + replacement)
    if name in row.connection_ids:
        row.connection_ids = {
            **row.connection_ids,
            replacement: row.connection_ids[name],
        }


async def update_connection(
    engine: AsyncEngine,
    user: Mapping[str, Any],
    name: str,
    replacement: str,
    revision: int | None,
    subscription: bool,
    *,
    provider: Provider | dict[str, Any] | None = None,
    method: str | None = None,
    key: str | None = None,
    defaults: FeatureFlags | None = None,
    video_generation: bool | None = None,
    circuit_breaker: CircuitBreaker | None = None,
) -> int:
    """Commit the account name, credentials and permissions as one revision."""
    async with AsyncSession(engine) as session, session.begin():
        row = await session.get(Workspace, user["owner"], with_for_update=True)
        if not row or row.identity != user["identity"] or not row.registered_at:
            raise ConnectionConflict("Sign in again.")
        if row.revision != revision:
            raise ConnectionConflict("Workspace changed. Refresh and try again.")
        raw = json.loads(json.dumps(row.config))
        if subscription:
            if not raw["accounts"].get(name, {}).get("home_id") or provider is not None:
                raise ConnectionConflict("Subscription settings are unavailable.")
        elif name not in raw["providers"]:
            raise ConnectionConflict("Connection no longer exists.")
        if replacement != name:
            await move_connection(session, row, raw, name, replacement, subscription)
        if provider is not None:
            await store_provider(session, row, raw, replacement, provider, method, key)
        _connection_options(
            raw, replacement, defaults, video_generation, circuit_breaker
        )
        row.config = raw
        configuration(row)
        row.revision += 1
        await audit.workspace(session, user, "provider_saved", name, replacement)
        return row.revision


async def clear_quota(session: AsyncSession, owner: str, name: str) -> None:
    snapshot = await session.get(InventorySnapshot, (owner, name))
    if snapshot:
        await session.delete(snapshot)
    record = await session.get(ConnectionUsage, (owner, name))
    if record and "quota" in record.activity:
        record.activity = {k: v for k, v in record.activity.items() if k != "quota"}


async def adjust_grants(
    session: AsyncSession, owner: str, old: str, new: str | None = None
) -> None:
    for table in (InventorySnapshot, ModelOverride, ModelMinute):
        action = (
            update(table).values(name=new.split("/", 1)[1]) if new else delete(table)
        )
        await session.exec(
            action.where(
                col(table.owner) == owner, col(table.name) == old.split("/", 1)[1]
            )
        )
    record = await session.get(ConnectionUsage, (owner, old.split("/", 1)[1]))
    if record:
        if new:
            record.name = new.split("/", 1)[1]
        else:
            await session.delete(record)
    for token in await session.exec(
        select(ApiToken).where(ApiToken.owner == owner).with_for_update()
    ):
        grants = token.policy.get("connections")
        if grants and old in grants:
            token.policy = {
                **token.policy,
                "connections": [
                    new if c == old else c for c in grants if new or c != old
                ],
            }


async def manage_token(
    engine: AsyncEngine,
    user: Mapping[str, Any],
    identifier: str,
    body: "TokenEdit | None" = None,
    *,
    paused: bool | None = None,
) -> dict[str, str]:
    async with AsyncSession(engine) as s, s.begin():
        row = await s.get(Workspace, user["owner"], with_for_update=True)
        if not row or row.identity != user["identity"] or not row.registered_at:
            raise ValueError
        token = (
            await s.exec(
                select(ApiToken)
                .where(
                    ApiToken.owner == row.id,
                    ApiToken.id == identifier,
                    ApiToken.issued_to == row.identity,
                )
                .with_for_update()
            )
        ).one_or_none()
        if not token:
            raise ValueError
        if paused is not None:
            await audit.workspace(
                s,
                user,
                "token_paused" if paused else "token_resumed",
                identifier,
                token.label,
            )
            token.policy = {**token.policy, "paused": paused}
            return {"id": identifier}
        if not body:
            secret = "air_" + secrets.token_urlsafe(36)
            await audit.workspace(s, user, "token_rotated", identifier, token.label)
            token.digest = digest(secret)
            return {"token": secret, "id": identifier}
        if not body.name.strip() or body.project not in configuration(row).projects:
            raise ValueError
        body.policy.validate_access(configuration(row), body.project)
        await audit.workspace(s, user, "token_updated", identifier, body.name.strip())
        token.label = body.name.strip()
        token.project = body.project
        token.policy = {
            **body.policy.model_dump(),
            "paused": token.policy.get("paused", False),
        }
        return {"id": identifier}


class PublicFeed(SQLModel, table=True):
    key: str = Field(primary_key=True)
    checked: int
    data: dict[str, Any] = Field(sa_column=Column(JSON))


class ScopedMetadata(SQLModel):
    owner: str = Field(foreign_key=WORKSPACE_FK, primary_key=True)
    name: str = Field(primary_key=True)


class InventorySnapshot(ScopedMetadata, table=True):
    checked: int
    data: dict[str, Any] = Field(sa_column=Column(JSON))


class ModelOverride(ScopedMetadata, table=True):
    model: str = Field(primary_key=True)
    checked: int
    data: dict[str, Any] = Field(sa_column=Column(JSON))


class ModelMinute(ScopedMetadata, table=True):
    model: str = Field(primary_key=True)
    minute: int = Field(primary_key=True)
    requests: int
    success: int
    timeouts: int
    limited: int
    duration: int
    first_ms: int
    first_count: int
    input_tokens: int
    output_tokens: int
    samples: int
    queue_ms: int
    structured: int
    valid: int
    checked_schema: int


class AliasRotation(SQLModel, table=True):
    owner: str = Field(foreign_key=WORKSPACE_FK, primary_key=True)
    name: str = Field(primary_key=True)
    fingerprint: str
    scores: dict[str, Any] = Field(sa_column=Column(JSON))


class AliasVersion(SQLModel, table=True):
    owner: str = Field(foreign_key=WORKSPACE_FK, primary_key=True)
    name: str = Field(primary_key=True)
    revision: int = Field(primary_key=True)
    created: int = Field(default_factory=lambda: int(time.time()))
    data: dict[str, Any] = Field(sa_column=Column(JSON))


class RequestLog(SQLModel, table=True):
    trace_id: str = Field(primary_key=True)
    owner: str = Field(foreign_key=WORKSPACE_FK)
    token_id: str = Field(foreign_key="apitoken.id")
    scope: str
    requested: str
    created: float
    dedupe: str | None = None
    data: dict[str, Any] = Field(sa_column=Column(JSON))
    # Neither field is returned by the token-scoped /v1/traces API.
    monitor: dict[str, Any] | None = Field(
        default=None, sa_column=Column(JSONB(none_as_null=True))
    )
    delivery: dict[str, Any] | None = Field(
        default=None, sa_column=Column(JSONB(none_as_null=True))
    )


class PlaygroundChat(SQLModel, table=True):
    id: str = Field(primary_key=True)
    owner: str = Field(foreign_key=WORKSPACE_FK, ondelete="CASCADE")
    # Members of a shared workspace only see their own conversations.
    author: str | None = None
    title: bytes
    updated: float
    head: str
    turns: int


class PlaygroundMessage(SQLModel, table=True):
    """Identical history and uploads are stored once per chat."""

    id: str = Field(primary_key=True)
    chat: str = Field(foreign_key="playgroundchat.id", ondelete="CASCADE")
    content: bytes


class PlaygroundTurn(SQLModel, table=True):
    id: str = Field(primary_key=True)
    chat: str = Field(foreign_key="playgroundchat.id", ondelete="CASCADE")
    number: int
    token_id: str
    created: float
    status: str
    request: bytes
    response: bytes | None = None
    duration_ms: int | None = None
    first_token_ms: int | None = None
    http_status: int | None = None
    request_id: str | None = None
    trace_id: str | None = None


class StoredResponse(SQLModel, table=True):
    id: str = Field(primary_key=True)
    owner: str = Field(foreign_key=WORKSPACE_FK, ondelete="CASCADE")
    token_id: str
    scope: str
    expires: float = Field(index=True)
    payload: bytes


class BatchInput(SQLModel, table=True):
    id: str = Field(primary_key=True)
    owner: str = Field(foreign_key=WORKSPACE_FK)
    token_id: str
    scope: str
    created: float
    payload: bytes
    size_bytes: int | None = None


class InferenceJob(SQLModel, table=True):
    """Queue inputs and results are encrypted. The request journal stays payload-free."""

    id: str = Field(primary_key=True)
    owner: str = Field(foreign_key=WORKSPACE_FK)
    # Immutable provenance and part of the encrypted payload binding. Revoking
    # the credential cancels pending work and leaves workspace history intact.
    token_id: str
    playground_author: str | None = None
    target: str | None = None
    batch: bool = False
    group_id: str | None = None
    group_item: bytes | None = None
    video_options: dict[str, Any] | None = Field(
        default=None, sa_column=Column(JSONB(none_as_null=True))
    )
    # The original can age out of history before an explicitly restarted job.
    restart_of: str | None = None
    scope: str
    dedupe: str = Field(unique=True)
    fingerprint: str
    status: str
    created: float
    deadline: float
    available: float
    started: float | None = None
    finished: float | None = None
    ticket: str | None = None
    lease_until: float | None = None
    expires: float | None = None
    trace_id: str | None = None
    error_code: str | None = None
    cost_reason: str | None = None
    http_status: int | None = None
    provider_status: int | None = None
    provider_error: dict[str, Any] | None = Field(
        default=None, sa_column=Column(JSONB(none_as_null=True))
    )
    request: bytes | None = None
    response: bytes | None = None


class MonitorHour(SQLModel, table=True):
    owner: str = Field(foreign_key=WORKSPACE_FK, primary_key=True)
    bucket: int = Field(primary_key=True)
    data: dict[str, Any] | None = Field(
        default=None, sa_column=Column(JSONB(none_as_null=True))
    )
    refreshed: int | None = None


class WorkerStatus(SQLModel, table=True):
    name: str = Field(primary_key=True)
    heartbeat: int
    cleanup: int
    interrupted: int


class AdmissionLease(SQLModel, table=True):
    trace_id: str = Field(primary_key=True)
    owner: str = Field(foreign_key=WORKSPACE_FK)
    project: str
    alias_path: list[str] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False)
    )
    connection: str | None = None
    created: float
    expires: float
