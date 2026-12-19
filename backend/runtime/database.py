"""PostgreSQL configuration. All mutable routing state is owned by a workspace."""

import asyncio
import hashlib
import json
import logging
import secrets
import time
from functools import cache
from pathlib import Path

import token_policy
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from cryptography.fernet import Fernet
from pydantic import SecretStr, TypeAdapter
from settings import (
    DatabaseSettings,
    EncryptionSettings,
    Name,
    Provider,
    Settings,
)
from sqlalchemy import JSON, URL, Column, create_engine, delete, text, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlmodel import Field, Session, SQLModel, select


class Workspace(SQLModel, table=True):
    id: str = Field(primary_key=True)
    identity: str | None = Field(default=None, unique=True)
    registered_at: int | None = None
    revision: int = 1
    config: dict = Field(sa_column=Column(JSON))
    rules: dict = Field(default_factory=dict, sa_column=Column(JSON))

    @property
    def disabled(self):
        return {
            name: [m for m, enabled in rules.items() if not enabled]
            for name, rules in self.rules.items()
        }

    credentials: dict = Field(default_factory=dict, sa_column=Column(JSON))


class ResetAttempt(SQLModel, table=True):
    owner: str = Field(foreign_key="workspace.id", primary_key=True)
    key: str = Field(primary_key=True)
    account: str
    at: int
    outcome: str


class ResetLedger:
    def __init__(self, engine, owner):
        self.engine = engine
        self.owner = owner

    def recent(self):
        with Session(self.engine) as session:
            return set(
                session.exec(
                    select(ResetAttempt.account).where(
                        ResetAttempt.owner == self.owner,
                        ResetAttempt.at > time.time() - 86400,
                    )
                )
            )

    def reserve(self, account, key, *, meter=None, reset_at=None):
        with Session(self.engine) as session, session.begin():
            # Lock a stable row even for an account's first attempt. Recheck
            # under the lock so competing workers cannot both spend a credit.
            if meter is not None:
                # Quota refresh may have blocked while the caller's token or
                # grant changed. Authorization locks the owner before the token.
                if meter.owner != self.owner or meter.authorized(session)[1]:
                    return False
            else:
                session.exec(
                    select(Workspace.id)
                    .where(Workspace.id == self.owner)
                    .with_for_update()
                ).one()
            now = int(time.time())
            if reset_at is not None and reset_at <= now + 3600:
                return False
            if (
                session.exec(
                    select(ResetAttempt.key).where(
                        ResetAttempt.owner == self.owner,
                        ResetAttempt.account == account,
                        ResetAttempt.at > now - 86400,
                    )
                ).first()
                is not None
            ):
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

    def finish(self, key, outcome):
        with Session(self.engine) as session, session.begin():
            attempt = session.get(ResetAttempt, (self.owner, key))
            attempt.outcome = outcome


class ConnectionUsage(SQLModel, table=True):
    owner: str = Field(foreign_key="workspace.id", primary_key=True)
    name: str = Field(primary_key=True)
    activity: dict = Field(default_factory=dict, sa_column=Column(JSON))


class ApiToken(SQLModel, table=True):
    digest: str = Field(primary_key=True)
    id: str = Field(default_factory=lambda: secrets.token_hex(16))
    owner: str = Field(foreign_key="workspace.id")
    policy: dict = Field(default_factory=dict, sa_column=Column(JSON))
    activity: dict = Field(default_factory=dict, sa_column=Column(JSON))
    issued_to: str
    label: str
    project: str
    created: int = Field(default_factory=lambda: int(time.time()))


class Browser(SQLModel, table=True):
    digest: str = Field(primary_key=True)
    expires: int
    data: dict = Field(sa_column=Column(JSON))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def identity(issuer, subject):
    return digest(json.dumps([issuer, subject]))


POOL_SIZE = 5
POOL_OVERFLOW = 10


def engine():
    env = DatabaseSettings()
    return create_engine(
        URL.create(
            "postgresql+psycopg",
            password=env.db_password.get_secret_value(),
            host=env.pghost,
            port=env.pgport,
            username=env.pguser,
            database=env.pgdatabase,
        ),
        pool_pre_ping=True,
        pool_size=POOL_SIZE,
        max_overflow=POOL_OVERFLOW,
        pool_timeout=4,
        hide_parameters=True,
        connect_args={"connect_timeout": 4, "options": "-c statement_timeout=5000"},
    )


def migration_config():
    migration = Config()
    migration.set_main_option(
        "script_location", str(Path(__file__).parent / "migrations")
    )
    return migration


@cache
def expected_heads():
    # The migration files are immutable within the running image.
    return frozenset(ScriptDirectory.from_config(migration_config()).get_heads())


def require_current(db):
    expected = expected_heads()
    with db.connect() as conn:
        installed = MigrationContext.configure(conn).get_current_heads()
        if not expected or set(installed) != expected:
            raise RuntimeError(
                "Database migrations required. Run the migrate service before the router."
            )


async def wait_current(engine, *, load=None):
    """Retry connection failures with capped backoff. A schema mismatch is fatal."""
    log = logging.getLogger("database")
    delay = 1
    while True:
        try:
            await asyncio.to_thread(require_current, engine)
            result = await asyncio.to_thread(load, engine) if load else None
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


def bootstrap(db):
    migration = migration_config()
    with db.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(168435887)"))
        migration.attributes["connection"] = conn
        command.upgrade(migration, "head")


def worker_configs(engine):
    with Session(engine) as session:
        rows = session.exec(
            select(Workspace)
            .where(
                Workspace.identity.is_not(None), Workspace.registered_at.is_not(None)
            )
            .order_by(Workspace.id)
        )
        return {
            row.id: configuration(row) for row in rows if row.config.get("accounts")
        }


def personal(config):
    return {
        "providers": list(config["providers"])
        + (["codex"] if config["accounts"] else []),
    }


def configuration(row):
    raw = dict(row.config)
    raw["projects"] = {**raw["projects"], "_personal": personal(raw)}
    return Settings.model_validate(raw)


def workspace_for_login(s, who, *, register: bool):
    # Serialize simultaneous first callbacks for this identity across API processes.
    s.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": int(who[:15], 16)})
    row = s.exec(select(Workspace).where(Workspace.identity == who)).one_or_none()
    if not register:
        return row if row and row.registered_at is not None else None
    if not row:
        row = Workspace(
            id=secrets.token_hex(16),
            identity=who,
            config={
                "providers": {},
                "projects": {},
                "accounts": {},
                "auto_reset": False,
            },
        )
        s.add(row)
    if row.registered_at is None:
        row.registered_at = int(time.time())
        s.flush()
    return row


def cipher():
    return Fernet(EncryptionSettings().credential_encryption_key.get_secret_value())


def account_key(owner, name, profile):
    if profile.auth != "api" or not profile.encrypted_key:
        raise ValueError("Workspace account has no saved API key")
    binding = json.loads(cipher().decrypt(profile.encrypted_key))
    if binding[:3] != ["codex", owner, name]:
        raise ValueError("Invalid account key binding")
    return SecretStr(binding[3])


def set_account(row, name, key=None):
    TypeAdapter(Name).validate_python(name)
    profile = {"auth": "chatgpt"}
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


def seal(owner, name, url, key):
    return cipher().encrypt(json.dumps([owner, name, url, key]).encode()).decode()


def read_key(row, name):
    if name in row.credentials:
        owner, provider, url, key = json.loads(cipher().decrypt(row.credentials[name]))
        if (owner, provider, url) != (
            row.id,
            name,
            row.config["providers"][name]["base_url"],
        ):
            raise ValueError("Invalid credential binding")
        return key
    return None


def describe(s, row):
    return {
        "owner": row.id,
        "revision": row.revision,
        "providers": {
            name: {
                "base_url": provider["base_url"],
                "provider_id": provider.get("provider_id"),
                "concurrency": provider["concurrency"],
                "token_field": provider["token_field"],
                "has_key": name in row.credentials and not provider.get("oauth"),
                "oauth": provider.get("oauth"),
            }
            for name, provider in row.config["providers"].items()
        },
        "codex": bool(row.config["accounts"]),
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
        "routes": row.config.get("routes", {}),
        "pool_features": row.config.get("pool_features", {}),
        "pools": row.config.get("pools", {}),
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
            for t in s.exec(select(ApiToken).where(ApiToken.owner == row.id))
        ],
    }


def issue(db, user, label, project, policy=None):
    """Only a session established by the OIDC callback can mint credentials."""
    with Session(db) as s, s.begin():
        row = s.get(Workspace, user["owner"], with_for_update=True)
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
        return {"token": value, "id": token.id}


def mutate(
    db,
    owner,
    action,
    *,
    label="",
    name="",
    model="",
    provider=None,
    key=None,
    method=None,
    projects=None,
    feature_change=None,
    route=None,
    members=None,
    pool_features=None,
    revision=None,
):
    from catalog import model_id

    with Session(db) as s, s.begin():
        row = s.exec(
            select(Workspace).where(Workspace.id == owner).with_for_update()
        ).one()
        raw = json.loads(json.dumps(row.config))
        providers = raw["providers"]
        if action == "show":
            return describe(s, row)
        if action in ("rename", "revoke"):
            t = s.exec(
                select(ApiToken).where(ApiToken.owner == owner, ApiToken.id == name)
            ).first()
            if not t:
                raise ValueError("Token not found")
            if action == "rename":
                if not label.strip() or len(label) > 100:
                    raise ValueError("Invalid token name")
                t.label = label.strip()
                return {"id": t.id}
            s.delete(t)
            return {"revoked": True}
        TypeAdapter(Name).validate_python(name)
        if action in ("create_route", "update_route", "delete_route"):
            if revision != row.revision:
                raise ConnectionConflict("Workspace changed. Reload before saving.")
            routes = raw.setdefault("routes", {})
            if (name in routes) == (action == "create_route"):
                raise ConnectionConflict("Route already exists or no longer available.")
            if action == "delete_route":
                del routes[name]
                # A new policy with a recycled name must not inherit token grants.
                for token in s.exec(
                    select(ApiToken).where(ApiToken.owner == owner).with_for_update()
                ):
                    allowed = token.policy.get("routes")
                    if allowed and name in allowed:
                        token.policy = {
                            **token.policy,
                            "routes": [key for key in allowed if key != name],
                        }
                s.execute(
                    delete(RouteVersion).where(
                        RouteVersion.owner == owner, RouteVersion.name == name
                    )
                )
            else:
                versions = s.exec(
                    select(RouteVersion)
                    .where(RouteVersion.owner == owner, RouteVersion.name == name)
                    .order_by(RouteVersion.revision.desc())
                ).all()
                if name in routes and (
                    not versions or versions[0].data != routes[name]
                ):
                    s.add(
                        RouteVersion(
                            owner=owner,
                            name=name,
                            revision=row.revision,
                            data=routes[name],
                        )
                    )
                routes[name] = route.model_dump()
                s.add(
                    RouteVersion(
                        owner=owner,
                        name=name,
                        revision=row.revision + 1,
                        data=routes[name],
                    )
                )
                for old in versions[18:]:
                    s.delete(old)
        elif action in ("create_pool", "update_pool", "delete_pool"):
            if revision != row.revision:
                raise ConnectionConflict("Workspace changed. Reload before saving.")
            pools = raw.setdefault("pools", {})
            if (name in pools) == (action == "create_pool"):
                raise ConnectionConflict("Pool already exists or no longer available.")
            policies = raw.setdefault("pool_features", {})
            if action == "delete_pool":
                if any(name in r["pools"] for r in raw.get("routes", {}).values()):
                    raise ConnectionConflict("Remove this pool from its routes first.")
                del pools[name]
                policies.pop(name, None)
            else:
                pools[name] = members
                if pool_features is not None:
                    flags = pool_features.model_dump(exclude_none=True)
                    if flags:
                        policies[name] = flags
                    else:
                        policies.pop(name, None)
        elif action == "features":
            if name not in providers and name not in raw["accounts"]:
                raise ValueError("Unknown provider")
            if row.revision != feature_change.revision:
                raise ConnectionConflict("Workspace changed. Reload before saving.")
            features = raw.setdefault("features", {})
            policy = features.setdefault(name, {})
            flags = feature_change.flags.model_dump(exclude_none=True)
            target, key = policy, "defaults"
            if feature_change.model is not None:
                target, key = (
                    policy.setdefault("models", {}),
                    model_id(feature_change.model),
                )
            if flags:
                target[key] = flags
            else:
                target.pop(key, None)
            if not policy.get("models"):
                policy.pop("models", None)
            if not policy:
                features.pop(name)
        elif action in ("enable", "disable", "reset"):
            if name not in providers and name not in raw["accounts"]:
                raise ValueError("Unknown provider")
            model_id(model)
            rules = dict(row.rules.get(name, {}))
            if action == "reset":
                rules.pop(model, None)
            else:
                rules[model] = action == "enable"
            row.rules = {**row.rules, name: rules}
        elif action in ("add", "update", "remove"):
            if name == "codex" or ((name in providers) != (action != "add")):
                raise ValueError("Provider conflict")
            if action == "add" and name in raw["accounts"]:
                raise ValueError("Connection name already in use")
            old = providers.get(name, {})
            creds = dict(row.credentials)
            if action == "remove":
                check_unpooled(raw, name)
                adjust_grants(s, owner, "provider/" + name)
                del providers[name]
                raw.get("features", {}).pop(name, None)
                creds.pop(name, None)
                row.rules = {k: v for k, v in row.rules.items() if k != name}
                projects = []
            else:
                item = Provider.model_validate(provider)
                if item.oauth or old.get("oauth"):
                    raise ValueError("Use OAuth to reconnect")
                if method and old:
                    if old["provider_id"] != item.provider_id:
                        raise ValueError("Provider cannot be changed")
                    if (
                        old["base_url"] != item.base_url
                        and method == "api_key"
                        and not key
                    ):
                        raise ConnectionConflict(
                            "Enter a new API key when changing the API base URL."
                        )
                if method == "api_key" and not key and name not in creds:
                    raise ValueError("API key required")
                if method and old:
                    item.token_field = old["token_field"]
                if item.base_url != old.get("base_url") or key is not None:
                    creds.pop(name, None)
                    clear_quota(s, owner, name)
                if key:
                    if (
                        not item.base_url.startswith("https://")
                        or not key.isascii()
                        or not key.isprintable()
                        or " " in key
                    ):
                        raise ValueError("Invalid provider credential")
                    creds[name] = seal(owner, name, item.base_url, key)
                providers[name] = item.model_dump()
            row.credentials = creds
            if projects is not None:
                if set(projects) - raw["projects"].keys():
                    raise ValueError("Unknown project")
                for project, options in raw["projects"].items():
                    allowed = options["providers"]
                    if project in projects and name not in allowed:
                        allowed.append(name)
                    if project not in projects and name in allowed:
                        allowed.remove(name)
        else:
            raise ValueError("Unknown action")
        row.config = raw
        configuration(row)
        row.revision += 1
        return {"revision": row.revision}


class ConnectionConflict(ValueError):
    pass


def check_unpooled(raw, name):
    if any(
        name in r["connections"]
        or any(
            (r.get(role) or {}).get("connection") == name
            for role in ("decision", "evaluator")
        )
        for r in raw.get("routes", {}).values()
    ):
        raise ConnectionConflict("Remove this connection from its routes first.")
    if any(name in group for group in raw.get("pools", {}).values()):
        raise ConnectionConflict("Remove this connection from its pool first.")


def rename_connection(engine, user, name, replacement, revision, subscription):
    """Change a routing name and every workspace reference in one transaction."""
    with Session(engine) as session, session.begin():
        row = session.get(Workspace, user["owner"], with_for_update=True)
        if not row or row.identity != user["identity"] or not row.registered_at:
            raise ConnectionConflict("Sign in again.")
        if row.revision != revision:
            raise ConnectionConflict("Workspace changed. Refresh and try again.")
        raw = json.loads(json.dumps(row.config))
        accounts, providers = raw["accounts"], raw["providers"]
        if (
            replacement in accounts
            or replacement in providers
            or replacement == "codex"
        ):
            raise ConnectionConflict(
                "Choose a unique name. The name codex is reserved."
            )
        if subscription:
            if not accounts.get(name, {}).get("home_id"):
                raise ConnectionConflict("Subscription cannot be renamed.")
            accounts[replacement] = accounts.pop(name)
            for project in raw["projects"].values():
                if project.get("pin") == name:
                    project["pin"] = replacement
        else:
            if name not in providers:
                raise ConnectionConflict("Connection no longer exists.")
            if name in row.credentials:
                key = read_key(row, name)
                creds = dict(row.credentials)
                del creds[name]
                creds[replacement] = seal(
                    row.id, replacement, providers[name]["base_url"], key
                )
                row.credentials = creds
            providers[replacement] = providers.pop(name)
            for project in raw["projects"].values():
                project["providers"] = [
                    replacement if p == name else p for p in project["providers"]
                ]
        features = raw.get("features", {})
        if name in features:
            features[replacement] = features.pop(name)
        if name in row.rules:
            rules = dict(row.rules)
            rules[replacement] = rules.pop(name)
            row.rules = rules
        for route in raw.get("routes", {}).values():
            for role in ("decision", "evaluator"):
                if (route.get(role) or {}).get("connection") == name:
                    route[role]["connection"] = replacement
            route["connections"] = [
                replacement if n == name else n for n in route["connections"]
            ]
        for group in raw.get("pools", {}).values():
            if name in group:
                group[group.index(name)] = replacement
        prefix = "codex/" if subscription else "provider/"
        adjust_grants(session, row.id, prefix + name, prefix + replacement)
        row.config = raw
        configuration(row)
        row.revision += 1
        return row.revision


def clear_quota(session, owner, name):
    snapshot = session.get(InventorySnapshot, (owner, name))
    if snapshot:
        session.delete(snapshot)
    record = session.get(ConnectionUsage, (owner, name))
    if record and "quota" in record.activity:
        record.activity = {k: v for k, v in record.activity.items() if k != "quota"}


def adjust_grants(session, owner, old, new=None):
    for table in (InventorySnapshot, ModelOverride, ModelMinute):
        action = (
            update(table).values(name=new.split("/", 1)[1]) if new else delete(table)
        )
        session.execute(
            action.where(table.owner == owner, table.name == old.split("/", 1)[1])
        )
    record = session.get(ConnectionUsage, (owner, old.split("/", 1)[1]))
    if record:
        if new:
            record.name = new.split("/", 1)[1]
        else:
            session.delete(record)
    for token in session.exec(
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


def manage_token(engine, user, identifier, body=None, *, paused=None):
    with Session(engine) as s, s.begin():
        row = s.get(Workspace, user["owner"], with_for_update=True)
        if not row or row.identity != user["identity"] or not row.registered_at:
            raise ValueError
        token = s.exec(
            select(ApiToken)
            .where(
                ApiToken.owner == row.id,
                ApiToken.id == identifier,
                ApiToken.issued_to == row.identity,
            )
            .with_for_update()
        ).one_or_none()
        if not token:
            raise ValueError
        if paused is not None:
            token.policy = {**token.policy, "paused": paused}
            return {"id": identifier}
        if not body:
            secret = "air_" + secrets.token_urlsafe(36)
            token.digest = digest(secret)
            return {"token": secret, "id": identifier}
        if not body.name.strip() or body.project not in configuration(row).projects:
            raise ValueError
        body.policy.validate_access(configuration(row), body.project)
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
    data: dict = Field(sa_column=Column(JSON))


class ScopedMetadata(SQLModel):
    owner: str = Field(foreign_key="workspace.id", primary_key=True)
    name: str = Field(primary_key=True)


class InventorySnapshot(ScopedMetadata, table=True):
    checked: int
    data: dict = Field(sa_column=Column(JSON))


class ModelOverride(ScopedMetadata, table=True):
    model: str = Field(primary_key=True)
    checked: int
    data: dict = Field(sa_column=Column(JSON))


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


class RouteVersion(SQLModel, table=True):
    owner: str = Field(foreign_key="workspace.id", primary_key=True)
    name: str = Field(primary_key=True)
    revision: int = Field(primary_key=True)
    created: int = Field(default_factory=lambda: int(time.time()))
    data: dict = Field(sa_column=Column(JSON))


class RequestLog(SQLModel, table=True):
    trace_id: str = Field(primary_key=True)
    owner: str = Field(foreign_key="workspace.id")
    token_id: str = Field(foreign_key="apitoken.id")
    scope: str
    requested: str
    created: float
    dedupe: str | None = None
    data: dict = Field(sa_column=Column(JSON))
    # Neither field is returned by the token-scoped /v1/traces API.
    monitor: dict | None = Field(
        default=None, sa_column=Column(JSONB(none_as_null=True))
    )
    delivery: dict | None = Field(
        default=None, sa_column=Column(JSONB(none_as_null=True))
    )


class MonitorHour(SQLModel, table=True):
    owner: str = Field(foreign_key="workspace.id", primary_key=True)
    bucket: int = Field(primary_key=True)
    data: dict | None = Field(default=None, sa_column=Column(JSONB(none_as_null=True)))
    refreshed: int | None = None


class WorkerStatus(SQLModel, table=True):
    name: str = Field(primary_key=True)
    heartbeat: int
    cleanup: int
    interrupted: int


class AdmissionLease(SQLModel, table=True):
    trace_id: str = Field(primary_key=True)
    owner: str = Field(foreign_key="workspace.id")
    project: str
    route: str
    connection: str | None = None
    created: float
    expires: float
