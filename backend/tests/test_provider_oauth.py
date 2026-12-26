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


def test_provider_must_have_oauth_and_valid_client_configuration(monkeypatch):
    clients = oauth.Clients(gemini_oauth_client_id="")
    with pytest.raises(ValueError):
        clients.fields("gemini")
    with pytest.raises(ValueError):
        oauth.destination("not-oauth")
    monkeypatch.setattr(oauth, "builtin", lambda _: None)
    with pytest.raises(ValueError, match="Unknown OAuth provider"):
        oauth.destination("xai")


@pytest.mark.parametrize(
    "data", [{"expires_in": 0}, {"expires_in": 30, "token_type": "Basic"}]
)
def test_unusable_tokens_are_not_persistable(data):
    with pytest.raises(ValueError):
        oauth.tokens(
            {**data, "access_token": "short", "refresh_token": "refresh"}, "xai", ""
        )


async def test_exchange_bounds_replies_and_requires_a_json_object():
    for reply, error in [(b" " * (1024**2 + 1), ValueError), (b"[]", TypeError)]:
        with pytest.raises(error):
            await oauth.post(
                "https://fixture.test/token",
                {},
                httpx.MockTransport(
                    lambda _, body=reply: httpx.Response(200, content=body)
                ),
            )


async def test_stored_credential_must_match_kind_revision_and_endpoint(storage):
    revision = await save_grok(storage, kind="gemini")
    async with AsyncSession(storage) as session:
        row = await db.require_workspace(session, "local")
        url = oauth.destination("xai")[1]
        with pytest.raises(ValueError, match="database engine"):
            oauth.credential(None, row, "work")
        for rev, endpoint in [
            (revision, url),
            (revision + 1, url),
            (revision, url + "/other"),
        ]:
            with pytest.raises(ValueError):
                oauth.current(row, rev, "work", "xai", endpoint)
        row.config["providers"]["work"].pop("oauth")
        with pytest.raises(TypeError, match="Unexpected OAuth"):
            oauth.credential(storage, row, "work")
    with pytest.raises(ValueError):
        await oauth.claim(storage, "gone", revision, "work", "xai", url, "test")


async def test_grok_client_prefers_override_and_rejects_bad_feed_values(
    storage, monkeypatch
):
    monkeypatch.setenv("METADATA_PUBLIC_SYNC", "true")
    monkeypatch.setenv("GROK_CLIENT_VERSION", "")
    async with AsyncSession(storage) as session, session.begin():
        feed = db.PublicFeed(key=oauth.GROK_FEED, checked=1, data={"version": "1.2.3"})
        session.add(feed)
        await session.flush()
        assert await oauth.client_version(session) == "1.2.3"
        monkeypatch.setenv("GROK_CLIENT_VERSION", "4.5.6")
        assert await oauth.client_version(session) == "4.5.6"
        monkeypatch.setenv("GROK_CLIENT_VERSION", "")
        feed.data = {"version": "untrusted\nheader"}
        assert await oauth.client_version(session) == oauth.GROK_BASELINE


async def test_rotation_completed_while_waiting_for_lock_reuses_new_token(
    storage, monkeypatch
):
    revision = await save_grok(storage)
    refresh = AsyncSession.refresh

    async def locked_read(session, row, *args, **kwargs):
        # Another client committed its refresh between our initial read and lock.
        await save_grok(storage, access="rotated", until=int(time.time()) + 3600)
        await refresh(session, row, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "refresh", locked_read)

    def unexpected(request):
        pytest.fail("The newly rotated token must be reused")

    headers = await oauth.oauth_headers(
        storage, "local", revision, "work", "xai", httpx.MockTransport(unexpected)
    )
    assert headers["Authorization"] == "Bearer rotated"


async def test_cancel_after_claim_commit_releases_only_its_own_lease(
    storage, monkeypatch
):
    revision = await save_grok(storage)
    claim = oauth.claim
    committed = asyncio.Event()

    async def pause_after_commit(*args):
        await claim(*args)
        committed.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(oauth, "claim", pause_after_commit)
    task = asyncio.create_task(
        oauth.oauth_headers(storage, "local", revision, "work", "xai")
    )
    await asyncio.wait_for(committed.wait(), 5)
    async with AsyncSession(storage) as session:
        assert await session.get(db.OAuthRefresh, ("local", "work")) is not None
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with AsyncSession(storage) as session:
        assert await session.get(db.OAuthRefresh, ("local", "work")) is None
    url = oauth.destination("xai")[1]
    await claim(storage, "local", revision, "work", "xai", url, "new-lease")
    await oauth.abandon(storage, "local", "work", "older-lease")
    async with AsyncSession(storage) as session:
        assert (
            await session.get(db.OAuthRefresh, ("local", "work"))
        ).ticket == "new-lease"


@pytest.mark.parametrize("replace_key", [False, True])
async def test_concurrent_workspace_edits_never_authorize_a_stale_request(
    storage, replace_key
):
    revision = await save_grok(storage)

    async def exchange(request):
        if replace_key:
            await save_grok(storage, access="replacement")
        else:
            async with AsyncSession(storage) as session, session.begin():
                row = await db.require_workspace(session, "local", lock=True)
                row.revision += 1
        return httpx.Response(
            200,
            json={
                "access_token": "updated",
                "expires_in": 3600,
                "refresh_token": "rotated",
            },
        )

    with pytest.raises(ValueError, match="reauthorization required"):
        await oauth.oauth_headers(
            storage, "local", revision, "work", "xai", httpx.MockTransport(exchange)
        )
    async with AsyncSession(storage) as session:
        row = await db.require_workspace(session, "local")
        key = db.read_key(row, "work")
        assert key["access"] == ("replacement" if replace_key else "updated")
        assert key["refresh"] == ("existing-refresh" if replace_key else "rotated")
        assert await session.get(db.OAuthRefresh, ("local", "work")) is None


async def test_permanent_key_cannot_be_sent_to_a_refresh_endpoint(storage):
    key = {"kind": "openrouter", "access": "permanent"}

    def unexpected(request):
        pytest.fail("Permanent keys have no refresh grant")

    destination = oauth.destination("openrouter")[1]
    transport = httpx.MockTransport(unexpected)
    with pytest.raises(ValueError, match="cannot be refreshed"):
        await oauth.rotate(
            storage,
            "local",
            1,
            "work",
            destination,
            key,
            "ticket",
            "original",
            transport,
        )


def test_grok_headers_require_a_client_version():
    key = {
        "kind": "xai",
        "access": "not-for-logs",
        "project": "",
        "refresh": "previous",
        "until": 123,
    }
    with pytest.raises(ValueError, match="client version"):
        oauth.authorization_headers(key, None)
