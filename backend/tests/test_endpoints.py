import socket
import ssl

import httpx
import pytest
from providers.endpoints import CheckedTransport, validate_destination


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:11434/v1",
        "https://[::1]/v1",
        "https://[::ffff:169.254.169.254]/v1",
        "http://169.254.169.254/latest",
        "https://[fd00:ec2::254]/",
        "https://168.63.129.16",
        "https://router/v1",
        "https://postgres/v1",
        "https://192.168.20.12:4501/v1",
        "https://192.168.20.12:5432/v1",
        "https://192.168.32.4/v1",
        "http://8.8.8.8/v1",
        "https://user:secret@8.8.8.8/v1",
        "https://8.8.8.8/?secret=key",
        "https://8.8.8.8/v1#foo",
        "https://8.8.8.8/v1/chat/completions",
    ],
)
async def test_reject_unsafe_destinations(monkeypatch, url):
    monkeypatch.setenv("PROVIDER_PRIVATE_HOSTS", '["192.168.20.0/24","fc00::/7"]')
    with pytest.raises(ValueError):
        await validate_destination(url)


async def test_approved_default_ports_stay_port_scoped(monkeypatch):
    monkeypatch.setenv(
        "PROVIDER_PRIVATE_HOSTS",
        '["192.168.20.10:443","192.168.20.11:80","[fc00::10]:443","llm.test:443"]',
    )
    await validate_destination("https://192.168.20.10/v1")
    await validate_destination("https://192.168.20.10:443/v1")
    await validate_destination("http://192.168.20.11/v1")
    await validate_destination("https://[fc00::10]/v1")
    await validate_destination("https://llm.test/v1")
    for url in [
        "http://192.168.20.10/v1",
        "https://192.168.20.10:444/v1",
        "https://192.168.20.11/v1",
        "https://[fc00::10]:8443/v1",
    ]:
        with pytest.raises(ValueError):
            await validate_destination(url)


async def test_recheck_and_pin_host(monkeypatch):
    monkeypatch.setenv("PROVIDER_PRIVATE_HOSTS", "[]")
    address = "8.8.8.8"

    def resolve(*args, **kw):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    base = "https://inference.example/v1"
    await validate_destination(base)
    calls = []

    async def send(self, request):
        calls.append(request)
        return httpx.Response(200, json={"data": []})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    async with httpx.AsyncClient(
        transport=CheckedTransport(base, ssl.create_default_context())
    ) as client:
        await client.get(base + "/models")
        assert calls[0].url.host == "8.8.8.8"
        assert (
            calls[0].headers["host"]
            == calls[0].extensions["sni_hostname"]
            == "inference.example"
        )
        address = 134744072  # Non-text resolver result, even for a public IP.
        with pytest.raises(httpx.ConnectError):
            await client.get(base + "/models")
        address = "192.168.31.12"
        with pytest.raises(httpx.ConnectError):
            await client.post(base + "/chat/completions", json={})
        assert len(calls) == 1


async def test_dispatch_borrows_only_without_explicit_transport(monkeypatch):
    from contextlib import AsyncExitStack
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from providers import Capabilities
    from providers.upstream import ProviderCall

    sockets = Mock()
    provider = SimpleNamespace(openai_api=False)
    meter = SimpleNamespace(
        owner="owner",
        revision=2,
        project="project",
        run=True,
        role="classifier",
        call={},
    )
    send = AsyncMock(return_value=httpx.Response(200))
    monkeypatch.setattr(ProviderCall, "_send_http", send)
    async with AsyncExitStack() as stack:
        call = ProviderCall("model", meter, None, stack)
        options = {
            "url": "https://example.test/v1/chat/completions",
            "headers": {},
            "tls": True,
            "source_name": "hosted",
            "provider": provider,
            "support": Capabilities(),
            "sockets": sockets,
            "decision": False,
            "include_usage": False,
            "policy": None,
        }
        explicit = httpx.MockTransport(lambda _: httpx.Response(200))
        await call.http({}, transport=explicit, **options)
        sockets.borrow.assert_not_called()
        assert send.await_args.kwargs["transport"] is explicit

        await call.http({}, transport=None, **options)
        sockets.borrow.assert_called_once_with(
            stack, ("owner", 2, "project", "hosted"), provider, True
        )
        assert send.await_args.kwargs["transport"] is sockets.borrow.return_value
        assert meter.call["status"] == 200

        sockets.borrow.side_effect = OSError()
        response = await call.http({}, transport=None, **options)
        assert response.status_code == 503
        assert send.await_count == 2


def test_private_host_allowlist_is_validated_and_only_applies_to_exact_local_url(
    monkeypatch,
):
    from providers.endpoints import Destinations, approved_hosts

    base = "http://local.example:8080/v1"
    monkeypatch.setenv(
        "LOCAL_PROVIDER_URLS", '{"vllm":"http://local.example:8080/v1/"}'
    )
    with pytest.raises(ValueError, match="Expected private host"):
        Destinations(provider_private_hosts=["local .example"])
    cfg = Destinations(provider_private_hosts=[])
    assert approved_hosts(base, cfg) == ["local.example:8080"]
    assert approved_hosts(base + "/other", cfg) == []
    assert cfg.provider_private_hosts == []


async def test_empty_dns_answer_is_rejected(monkeypatch):
    monkeypatch.setenv("PROVIDER_PRIVATE_HOSTS", "[]")
    monkeypatch.setenv("LOCAL_PROVIDER_URLS", "{}")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [])
    with pytest.raises(ValueError):
        await validate_destination("https://empty.example/v1")


async def test_pool_saturation_preserves_borrowers_and_evicts_only_idle_connections():
    from contextlib import AsyncExitStack

    from config.settings import Provider
    from providers.endpoints import BorrowedTransport, Connections

    url = "https://inference.example/v1"
    tls = ssl.create_default_context()
    provider = Provider(base_url=url, provider_id="custom-endpoint")
    cache = Connections()

    def key(i):
        return ("owner", 1, "project", str(i))

    async with AsyncExitStack() as stack:
        stack.push_async_callback(cache.close)
        assert cache.borrow(stack, key(0), Provider(base_url=url), tls) is None
        async with AsyncExitStack() as first:
            assert isinstance(
                cache.borrow(first, key(0), provider, tls), BorrowedTransport
            )
            for i in range(1, 128):
                assert isinstance(
                    cache.borrow(stack, key(i), provider, tls), BorrowedTransport
                )
            overflow = cache.borrow(stack, key(128), provider, tls)
            assert isinstance(overflow, CheckedTransport)
            await overflow.aclose()
            assert key(128) not in cache.entries
            assert key(0) in cache.entries
        assert isinstance(
            cache.borrow(stack, key(129), provider, tls), BorrowedTransport
        )
        assert set(cache.entries) == {key(i) for i in range(1, 128)} | {key(129)}
    assert not cache.entries
