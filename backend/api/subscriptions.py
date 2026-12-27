"""Workspace-scoped, session-bound ChatGPT device authorization."""

import asyncio
import json
import secrets
import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal, Unpack, overload
from weakref import WeakValueDictionary

from api.errors import error_response
from concurrency.async_work import decode, file_io
from config.settings import AccountDefaults, Name, Strict
from fastapi import FastAPI, HTTPException, params
from fastapi.responses import JSONResponse
from inference.pool import Account
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import audit
from storage import database as db
from websockets.asyncio.client import connect

if TYPE_CHECKING:
    from api.workspace import ConnectionChanges
    from gateway import Workers
    from websockets.asyncio.client import ClientConnection


class Challenge(Strict):
    attempt: str
    verification_url: str
    code: str


class Progress(Strict):
    status: Literal["waiting", "connected"]


@dataclass
class Pending:
    name: str
    session: str
    attempt: str
    account: Account
    login: asyncio.Task[None]
    expiry: asyncio.TimerHandle
    preferences: AccountDefaults | None = None


def _device_challenge(data: object) -> tuple[object, str, str]:
    if not isinstance(data, dict):
        raise TypeError("Invalid device response")
    login_id = data["loginId"]
    code = data["userCode"]
    url = data["verificationUrl"]
    if (
        data["type"] != "chatgptDeviceCode"
        or not login_id
        or url != "https://auth.openai.com/codex/device"
        or not isinstance(code, str)
        or not 1 <= len(code) <= 64
        or not code.isprintable()
    ):
        raise ValueError("Invalid device response")
    return login_id, url, code


async def _wait_for_login(ws: "ClientConnection", login_id: object) -> None:
    while True:
        event = await decode(await ws.recv())
        if event.get("method") != "account/login/completed":
            continue
        status = event["params"]
        if status.get("loginId") != login_id:
            continue
        if status.get("success") is not True:
            raise ValueError("Device login refused")
        return


async def authorize(
    account: Account, challenge: asyncio.Future[tuple[str, str]]
) -> None:
    if account.home is None:
        raise ValueError("Device sign-in requires an account home")
    # Keep the notification channel alive until the matching login completes.
    async with connect(account.url, proxy=None, open_timeout=5, close_timeout=1) as ws:

        async def send(
            method: str, params: dict[str, Any], identifier: int | None = None
        ) -> None:
            body: dict[str, Any] = {"method": method, "params": params}
            if identifier is not None:
                body["id"] = identifier
            await ws.send(json.dumps(body))

        async def result(identifier: int) -> object:
            while True:
                event = await decode(await ws.recv())
                if event.get("id") == identifier and "method" not in event:
                    return event["result"]

        await send(
            "initialize", {"clientInfo": {"name": "ai-gateway", "version": "1"}}, 1
        )
        await result(1)
        await send("initialized", {})
        await send("account/login/start", {"type": "chatgptDeviceCode"}, 2)
        login_id, url, code = _device_challenge(await result(2))
        challenge.set_result((url, code))
        await _wait_for_login(ws, login_id)
        await send("account/read", {"refreshToken": False}, 3)
        reply = await result(3)
        if not isinstance(reply, dict) or not isinstance(reply.get("account"), dict):
            raise TypeError("Invalid account response")
        account_info = reply["account"]
        if account_info.get("type") != "chatgpt" or not await file_io(
            (account.home / "auth.json").is_file
        ):
            raise ValueError("Subscription sign-in incomplete")


async def check_capacity(
    engine: AsyncEngine,
    user: dict[str, Any],
    name: str,
    preferences: AccountDefaults | None = None,
) -> None:
    async with AsyncSession(engine) as session:
        row = await session.get(db.Workspace, user["owner"])
        if not row or row.identity != user["identity"] or row.registered_at is None:
            raise HTTPException(401, "Sign in required")
        if preferences is not None:
            if preferences.video_generation is not None:
                raise HTTPException(422, "Video is unavailable for this connection.")
            if preferences.revision != row.revision:
                raise HTTPException(409, "Workspace changed. Reload before connecting.")
        if name in row.config["providers"] or name == "codex":
            raise HTTPException(409, "Connection name already in use")
        accounts = row.config["accounts"]
        if name in accounts and not accounts[name].get("home_id"):
            raise HTTPException(409, "This account is managed by the operator.")
        if name not in accounts and len(accounts) >= 64:
            raise HTTPException(409, "Workspace account limit reached.")


def _check_removal(row: db.Workspace, name: str) -> None:
    if name not in row.config["accounts"]:
        raise HTTPException(404, "Account not found")
    try:
        db.check_unused(row.config, name)
    except db.ConnectionConflict as exc:
        raise HTTPException(409, str(exc)) from None


async def save(
    engine: AsyncEngine,
    user: dict[str, Any],
    name: str,
    home_id: str | None,
    preferences: AccountDefaults | None = None,
) -> bool:
    async with AsyncSession(engine) as session, session.begin():
        row = await session.get(db.Workspace, user["owner"], with_for_update=True)
        if not row or row.identity != user["identity"] or row.registered_at is None:
            raise HTTPException(401, "Sign in required")
        if preferences and preferences.revision != row.revision:
            raise HTTPException(409, "Workspace changed. Start authorization again.")
        accounts = dict(row.config["accounts"])
        if home_id and (name in row.config["providers"] or name == "codex"):
            raise HTTPException(409, "Connection name already in use")
        previous = accounts.get(name)
        if previous is not None and not previous.get("home_id"):
            raise HTTPException(409, "This account is managed by the operator.")
        if home_id is None:
            event: audit.Action = "provider_removed"
            _check_removal(row, name)
            await db.adjust_grants(session, row.id, "codex/" + name)
            del accounts[name]
        else:
            event = "provider_saved"
            await db.clear_quota(session, row.id, name)
            accounts[name] = {**(previous or {}), "auth": "chatgpt", "home_id": home_id}
        row.config = {**row.config, "accounts": accounts}
        if preferences:
            db.set_preferences(row.config, name, preferences)
        if home_id is None:
            row.config.get("features", {}).pop(name, None)
            row.rules = {k: v for k, v in row.rules.items() if k != name}
        try:
            cfg = db.configuration(row)
        except ValueError:
            raise HTTPException(
                409,
                "Check the account limit and project pins before changing this account.",
            ) from None
        row.revision += 1
        await audit.workspace(session, user, event, name, name)
        return cfg.auto_reset


class Subscriptions:
    def __init__(self, engine: AsyncEngine, workers: "Workers") -> None:
        self.engine = engine
        self.workers = workers
        self.pending: dict[str, Pending] = {}
        # Only active sign-ins and workspace mutations need to retain a lock.
        self.locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self.starting: set[str] = set()
        self.expirations: set[asyncio.Task[None]] = set()

    def lock(self, owner: str) -> asyncio.Lock:
        return self.locks.setdefault(owner, asyncio.Lock())

    async def discard(self, pending: Pending) -> None:
        pending.expiry.cancel()
        pending.login.cancel()
        await asyncio.gather(pending.login, return_exceptions=True)
        await self.workers.stop(pending.account)
        if pending.account.home is not None:
            await file_io(shutil.rmtree, pending.account.home, True)

    def schedule_expiry(self, owner: str, attempt: str) -> None:
        task = asyncio.create_task(self.expire(owner, attempt))
        self.expirations.add(task)
        task.add_done_callback(self.expirations.discard)

    async def expire(self, owner: str, attempt: str) -> None:
        async with self.lock(owner):
            pending = self.pending.get(owner)
            if pending and pending.attempt == attempt:
                await self.discard(self.pending.pop(owner))

    async def close(self) -> None:
        await asyncio.gather(*self.expirations, return_exceptions=True)
        for item in self.pending.copy().values():
            await self.discard(item)
        self.pending.clear()

    async def begin(
        self,
        user: dict[str, Any],
        name: str,
        preferences: AccountDefaults | None = None,
    ) -> Challenge:
        owner = user["owner"]
        async with self.lock(owner):
            await check_capacity(self.engine, user, name, preferences)
            if owner in self.pending:
                old = self.pending[owner]
                if old.session != user["csrf"]:
                    raise HTTPException(
                        409, "A device login is already pending in another session."
                    )
                await self.discard(self.pending.pop(owner))
            if len(self.pending) + len(self.starting) >= 8:
                raise HTTPException(429, "Too many pending sign-ins. Try again later.")
            self.starting.add(owner)
            loop = asyncio.get_running_loop()
            challenge: asyncio.Future[tuple[str, str]] = loop.create_future()
            attempt = secrets.token_hex(16)
            account = None
            login = None
            try:
                async with asyncio.timeout(25):
                    account = await self.workers.start_device(
                        owner, name, secrets.token_hex(16)
                    )
                    login = asyncio.create_task(authorize(account, challenge))
                    await asyncio.wait(
                        (challenge, login), return_when=asyncio.FIRST_COMPLETED
                    )
                    if login.done():
                        login.result()
                    url, code = challenge.result()
                timer = loop.call_later(900, self.schedule_expiry, owner, attempt)
                self.pending[owner] = Pending(
                    name, user["csrf"], attempt, account, login, timer, preferences
                )
                return Challenge(attempt=attempt, verification_url=url, code=code)
            except BaseException as exc:
                if login:
                    login.cancel()
                    await asyncio.gather(login, return_exceptions=True)
                if account:
                    await self.workers.stop(account)
                    if account.home is not None:
                        await file_io(shutil.rmtree, account.home, True)
                if not isinstance(exc, Exception):
                    raise
                raise HTTPException(
                    502, "Could not start ChatGPT sign-in. Try again."
                ) from None

            finally:
                self.starting.discard(owner)

    @overload
    async def poll(
        self, user: dict[str, Any], attempt: str, cancel: Literal[False] = False
    ) -> Progress: ...

    @overload
    async def poll(
        self, user: dict[str, Any], attempt: str, cancel: Literal[True]
    ) -> None: ...

    async def poll(
        self, user: dict[str, Any], attempt: str, cancel: bool = False
    ) -> Progress | None:
        owner = user["owner"]
        async with self.lock(owner):
            item = self.pending.get(owner)
            if not item or item.session != user["csrf"] or item.attempt != attempt:
                raise HTTPException(404, "Device sign-in expired. Start again.")
            if cancel:
                await self.discard(self.pending.pop(owner))
                return None
            if not item.login.done():
                return Progress(status="waiting")
            if (
                item.login.cancelled()
                or item.login.exception() is not None
                or item.account.home is None
                or not self.workers.alive(item.account)
            ):
                await self.discard(self.pending.pop(owner))
                raise HTTPException(
                    400, "ChatGPT sign-in failed or expired. Start again."
                )
            try:
                auto_reset = await save(
                    self.engine,
                    user,
                    item.name,
                    item.account.home.name,
                    item.preferences,
                )
            except HTTPException:
                await self.discard(self.pending.pop(owner))
                raise
            item.expiry.cancel()
            self.pending.pop(owner)
            await self.workers.replace(owner, item.name, item.account, auto_reset)
            return Progress(status="connected")

    async def update_connection(
        self,
        user: dict[str, Any],
        name: str,
        replacement: str,
        revision: int | None,
        subscription: bool,
        **changes: Unpack["ConnectionChanges"],
    ) -> int:
        owner = user["owner"]
        async with self.lock(owner):
            pending = self.pending.get(owner)
            if pending and pending.name in (name, replacement):
                raise HTTPException(
                    409, "Finish or cancel the pending device login first."
                )
            account = None
            if subscription and name != replacement:
                pool = self.workers.pools.get(owner)
                account = (
                    next((a for a in pool.accounts if a.name == name), None)
                    if pool
                    else None
                )
                if not account:
                    raise HTTPException(409, "Subscription worker unavailable.")
            result = await db.update_connection(
                self.engine,
                user,
                name,
                replacement,
                revision,
                subscription,
                **changes,
            )
            if account is not None:
                account.name = replacement
                await self.workers.publish()
            return result

    async def disconnect(self, user: dict[str, Any], name: str) -> None:
        owner = user["owner"]
        async with self.lock(owner):
            if owner in self.pending and self.pending[owner].name == name:
                await self.discard(self.pending.pop(owner))
            auto_reset = await save(self.engine, user, name, None)
            await self.workers.replace(owner, name, None, auto_reset)


def routes(
    api: FastAPI, session: params.Depends, subscriptions: Subscriptions | None
) -> None:
    unavailable = error_response("Device login is unavailable.")
    expired = error_response("The device sign-in attempt expired or was not found.")
    sign_in = error_response("Sign in to manage subscriptions.")
    conflict = error_response(
        "The workspace or connection changed, or the account limit was reached."
    )

    def manager() -> Subscriptions:
        if subscriptions is None:
            raise HTTPException(503, "Device login unavailable")
        return subscriptions

    @api.post(
        "/api/workspace/subscriptions/{name}/login",
        operation_id="startSubscription",
        responses={
            422: error_response(
                "The input is invalid or this connection does not support video."
            ),
            401: sign_in,
            409: conflict,
            429: error_response("Too many device sign-ins are pending."),
            502: error_response("The provider could not start device sign-in."),
            503: unavailable,
        },
        response_model=Challenge,
    )
    async def begin(
        name: Name,
        user: Annotated[dict[str, Any], session],
        preferences: AccountDefaults | None = None,
    ) -> JSONResponse:
        challenge = await manager().begin(user, name, preferences)
        return JSONResponse(
            challenge.model_dump(), headers={"Cache-Control": "no-store"}
        )

    @api.post(
        "/api/workspace/device-logins/{attempt}",
        operation_id="checkSubscription",
        responses={
            400: error_response("Provider sign-in failed or expired."),
            401: sign_in,
            404: expired,
            409: conflict,
            503: unavailable,
        },
    )
    async def poll(attempt: Name, user: Annotated[dict[str, Any], session]) -> Progress:
        return await manager().poll(user, attempt)

    @api.delete(
        "/api/workspace/device-logins/{attempt}",
        operation_id="cancelSubscription",
        responses={404: expired, 503: unavailable},
        status_code=204,
    )
    async def cancel(attempt: Name, user: Annotated[dict[str, Any], session]) -> None:
        await manager().poll(user, attempt, True)

    @api.delete(
        "/api/workspace/subscriptions/{name}",
        operation_id="disconnectSubscription",
        responses={
            401: sign_in,
            404: error_response("Subscription account not found."),
            409: conflict,
            503: unavailable,
        },
        status_code=204,
    )
    async def disconnect(name: Name, user: Annotated[dict[str, Any], session]) -> None:
        await manager().disconnect(user, name)
