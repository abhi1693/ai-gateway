"""Provider refresh uses one workspace lease and preserves rotated credentials."""

import asyncio
import time

import httpx
import pytest
from identity import provider_oauth as oauth
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db


async def save_grok(storage, **overrides):
    url = oauth.destination("xai")[1]
    key = {
        "kind": "xai",
        "access": "original",
        "refresh": "existing-refresh",
        "project": "",
        "until": 0,
        **overrides,
    }
    async with AsyncSession(storage) as session, session.begin():
        row = await db.require_workspace(session, "local", lock=True)
        row.config = {
            **row.config,
            "providers": {"work": {"base_url": url, "oauth": "xai"}},
        }
        row.credentials = {"work": db.seal(row.id, "work", url, key)}
        return row.revision


async def test_concurrent_refresh_preserves_omitted_refresh_token(storage):
    revision = await save_grok(storage)
    requests = 0
    started = asyncio.Event()
    resume = asyncio.Event()

    async def exchange(request):
        nonlocal requests
        requests += 1
        started.set()
        await resume.wait()
        return httpx.Response(200, json={"access_token": "fresh", "expires_in": 3600})

    async def resolve():
        return await oauth.oauth_headers(
            storage, "local", revision, "work", "xai", httpx.MockTransport(exchange)
        )

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(resolve())
        await started.wait()
        second = tasks.create_task(resolve())
        # A second claimant cannot take the lease while the provider is responding.
        assert await oauth.claim(
            storage,
            "local",
            revision,
            "work",
            "xai",
            oauth.destination("xai")[1],
            "other",
        ) == (None, None, None)
        resume.set()

    assert requests == 1
    assert first.result() == second.result()
    assert first.result()["Authorization"] == "Bearer fresh"
    async with AsyncSession(storage) as session:
        row = await db.require_workspace(session, "local")
        assert db.read_key(row, "work")["refresh"] == "existing-refresh"
        assert await session.get(db.OAuthRefresh, ("local", "work")) is None


@pytest.mark.parametrize(
    "invalid", [{"project": None}, {"refresh": []}, {"until": "invalid"}]
)
async def test_invalid_stored_oauth_record_requires_reauthorization(storage, invalid):
    revision = await save_grok(storage, **{"until": int(time.time()) + 3600, **invalid})

    def unexpected(request):
        pytest.fail("An invalid credential should not initiate a refresh")

    with pytest.raises(ValueError, match="^Provider reauthorization required$"):
        await oauth.oauth_headers(
            storage, "local", revision, "work", "xai", httpx.MockTransport(unexpected)
        )
