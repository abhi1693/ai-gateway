"""Identity, network policy and cancellation boundaries."""

import asyncio
import json
import signal
import time
from unittest.mock import AsyncMock, Mock

import httpx
import jwt
import metadata_worker
import pytest
from concurrency import async_work
from cryptography.hazmat.primitives.asymmetric import rsa
from identity import auth, oidc
from media import openai_video, openrouter_video
from media.video_delivery import VideoError
from providers import endpoints


def test_oidc_requires_unique_matching_key_and_valid_signature():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    public["kid"] = "one"
    config = auth.Login(
        issuer="https://issuer.test", client_id="client", origin="https://app.test"
    )
    now = int(time.time())
    claims = {
        "iss": config.issuer,
        "sub": "user",
        "aud": config.client_id,
        "iat": now,
        "exp": now + 60,
        "nonce": "nonce",
    }
    token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "one"})
    keys = {"keys": [public]}
    assert oidc.user_claims(token, keys, config, "nonce") == claims
    # A key ID must identify one signing key even across algorithm changes.
    with pytest.raises(ValueError):
        oidc.user_claims(
            token, {"keys": [public, {**public, "alg": "RS512"}]}, config, "nonce"
        )
    # Providers may omit alg on a signing key. Keep the configured RSA options.
    alternate = jwt.encode(claims, key, algorithm="RS512", headers={"kid": "one"})
    assert oidc.user_claims(alternate, keys, config, "nonce") == claims
    with pytest.raises(ValueError):
        oidc.user_claims(token, {"keys": [public, public]}, config, "nonce")
    with pytest.raises(ValueError):
        oidc.user_claims(token, keys, config, "different")
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    wrong = jwt.encode(claims, other, algorithm="RS256", headers={"kid": "one"})
    # Both sign-in adapters must reject an untrusted signature before returning claims.
    with pytest.raises(jwt.InvalidSignatureError):
        oidc.verified_claims(
            wrong,
            keys,
            algorithms=["RS256"],
            issuer=config.issuer,
            audience=config.client_id,
            required=["sub"],
        )
    with pytest.raises(jwt.InvalidSignatureError):
        oidc.user_claims(wrong, keys, config, "nonce")


@pytest.mark.parametrize(
    "ip", ["fd00:ec2::254", "168.63.129.16", "::ffff:168.63.129.16"]
)
def test_platform_addresses_remain_blocked_for_approved_hosts(ip):
    with pytest.raises(ValueError):
        endpoints.check_address(
            httpx.URL("https://provider.test"), ip, ["provider.test"]
        )


async def test_complete_defers_repeated_cancellation():
    started = asyncio.Event()
    release = asyncio.Event()
    settled = asyncio.Event()

    async def operation():
        started.set()
        await release.wait()
        settled.set()

    task = asyncio.create_task(async_work.complete(operation()))
    await started.wait()
    for _ in range(2):
        task.cancel("disconnect")
        await asyncio.sleep(0)
        assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError, match="disconnect"):
        await task
    assert settled.is_set()


async def test_worker_propagates_cancellation_after_disposal(monkeypatch):
    engine = AsyncMock()
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "add_signal_handler", Mock())
    remove = Mock()
    monkeypatch.setattr(loop, "remove_signal_handler", remove)
    monkeypatch.setattr(metadata_worker.db, "engine", lambda: engine)
    monkeypatch.setattr(
        metadata_worker, "serve", AsyncMock(side_effect=asyncio.CancelledError())
    )
    with pytest.raises(asyncio.CancelledError):
        await metadata_worker.main()
    remove.assert_called_once_with(signal.SIGTERM)
    engine.dispose.assert_awaited_once()


async def test_video_cleanup_closes_response_without_reading_body():
    async def unexpected_body():
        pytest.fail("Cleanup must not download content")
        yield b""

    response = httpx.Response(204, content=unexpected_body())

    def handle(request):
        assert request.method == "DELETE"
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        await openai_video.remove(client, {}, "https://provider.test/container")
    assert response.is_closed


async def test_video_poll_rejects_changed_job(monkeypatch):
    url = openrouter_video.VIDEOS + "/job"
    fetch = AsyncMock(
        side_effect=[
            {"id": "job", "polling_url": url, "status": "pending"},
            {"id": "other"},
        ]
    )
    monkeypatch.setattr(openrouter_video, "fetch", fetch)
    monkeypatch.setattr(openrouter_video, "POLL_SECONDS", 0)
    async with httpx.AsyncClient() as client:
        with pytest.raises(VideoError) as exc:
            await openrouter_video.generate(client, {}, None, "model", "prompt")
        assert exc.value.code == "invalid_provider_response"
        fetch.assert_awaited_with(client, {}, None, url)


async def test_metadata_worker_needs_a_shutdown_target_before_allocating_resources(
    monkeypatch,
):
    runtime = Mock(wraps=asyncio)
    runtime.current_task.return_value = None
    connect = Mock()
    monkeypatch.setattr(metadata_worker, "asyncio", runtime)
    monkeypatch.setattr(metadata_worker.db, "engine", connect)
    with pytest.raises(RuntimeError, match="task"):
        await metadata_worker.main()
    connect.assert_not_called()
