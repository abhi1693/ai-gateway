"""Check user-selected destinations and pin each outbound connection to a checked IP."""

import asyncio
import socket
from contextlib import AsyncExitStack
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from ssl import SSLContext
from urllib.parse import urlsplit

import httpx
from config.settings import PRIVATE_NETWORKS, Environment, Provider
from pydantic import Field, field_validator


class Destinations(Environment):
    provider_private_hosts: list[str] = Field(default_factory=list)
    pghost: str = "postgres"
    pgport: int = 5432

    @field_validator("provider_private_hosts")
    @classmethod
    def valid_hosts(cls, values: list[str]) -> list[str]:
        for entry in values:
            if "/" in entry:
                ip_network(entry)
            elif not entry.strip() or any(c.isspace() for c in entry):
                raise ValueError("Expected private host, host:port or CIDR")
        return values


# Cloud infrastructure addresses stay blocked even for explicitly approved hosts.
BLOCKED_PLATFORM_ADDRESSES = frozenset(
    (ip_address("fd00:ec2::254"), ip_address("168.63.129.16"))
)
BLOCKED_PORTS = {2375, 2376, 4501, 4502, 5432, *range(4600, 4664)}


def validate_url(value: str, config: Destinations) -> httpx.URL:
    parsed = urlsplit(value)
    if (
        not value.isascii()
        or not value.isprintable()
        or any(c in value for c in ("?", "#", "@", "%", "\\", " "))
    ):
        raise ValueError
    url = httpx.URL(value)
    host = url.host.rstrip(".")
    if (
        not host
        or url.scheme not in ("http", "https")
        or parsed.hostname != url.host
        or url.port in BLOCKED_PORTS
        or url.port == config.pgport
        or url.port == 0
        or url.path.rstrip("/").endswith(("/models", "/chat/completions"))
        or host
        in {
            "localhost",
            "router",
            "postgres",
            "metadata.google.internal",
            "metadata",
            config.pghost.lower(),
        }
        or host.endswith((".localhost", ".invalid"))
    ):
        raise ValueError
    return url


def approved_host(url: httpx.URL, approved: list[str]) -> bool:
    # HTTPX omits the scheme's default port from netloc. An approval for
    # host:443 must still match HTTPS, without authorizing other ports.
    host = f"[{url.host}]" if ":" in url.host else url.host
    port = url.port or (443 if url.scheme == "https" else 80)
    allowed = {url.host, host, f"{host}:{port}"}
    return any(entry.lower() in allowed for entry in approved)


def check_address(
    url: httpx.URL, address: str | IPv4Address | IPv6Address, approved: list[str]
) -> None:
    ip = ip_address(address)
    if isinstance(ip, IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if (
        ip in BLOCKED_PLATFORM_ADDRESSES
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
    ):
        raise ValueError
    if any(ip in network for network in PRIVATE_NETWORKS):
        if approved_host(url, approved):
            return
        for entry in approved:
            if "/" in entry and ip in ip_network(entry):
                return
        raise ValueError
    if not ip.is_global or url.scheme != "https":
        raise ValueError


def approved_hosts(base_url: str, config: Destinations) -> list[str]:
    from providers import LocalEndpoints

    hosts = list(config.provider_private_hosts)
    defaults = LocalEndpoints().local_provider_urls.values()
    if any(base_url == v.rstrip("/") for v in defaults):
        hosts.append(httpx.URL(base_url).netloc.decode())
    return hosts


async def _checked_address(url: httpx.URL, hosts: list[str]) -> str:
    async with asyncio.timeout(5):
        records = await asyncio.get_running_loop().getaddrinfo(
            url.host,
            url.port or (443 if url.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    if not records:
        raise ValueError
    addresses: list[str] = []
    for record in records:
        address = record[4][0]
        if not isinstance(address, str) or not address:
            raise ValueError
        check_address(url, address, hosts)
        addresses.append(address)
    return addresses[0]


async def pinned_address(base: str) -> tuple[httpx.URL, str]:
    config = Destinations()
    url = validate_url(base, config)
    return url, await _checked_address(url, approved_hosts(base, config))


async def validate_destination(value: str) -> None:
    config = Destinations()
    url = validate_url(value, config)
    try:
        ip = ip_address(url.host)
    except ValueError:
        approved = approved_hosts(value, config)
        if approved_host(url, approved):
            # Explicitly configured servers may be offline during setup.
            return
        await _checked_address(url, approved)
    else:
        check_address(url, ip, approved_hosts(value, config))


class CheckedTransport(httpx.AsyncHTTPTransport):
    def __init__(self, base_url: str, tls: SSLContext) -> None:
        super().__init__(verify=tls, trust_env=False)
        self.base = base_url

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            url, address = await pinned_address(self.base)
        except (OSError, ValueError, httpx.InvalidURL) as exc:
            raise httpx.ConnectError(
                "Provider destination unavailable", request=request
            ) from exc
        # Keep the original Host header and TLS server name. Never resolve the name a second time.
        pinned = httpx.Request(
            request.method,
            request.url.copy_with(host=address),
            headers=request.headers,
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": url.host},
        )
        return await super().handle_async_request(pinned)


def provider_transport(
    provider: Provider, tls: SSLContext, transport: httpx.AsyncBaseTransport | None
) -> httpx.AsyncBaseTransport | None:
    if transport is not None or not provider.provider_id:
        return transport
    return CheckedTransport(provider.base_url, tls)


class BorrowedTransport(httpx.AsyncBaseTransport):
    """Clients own their headers and cookie jar. Only the verified sockets are reused."""

    def __init__(self, transport: httpx.AsyncBaseTransport) -> None:
        self.transport = transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self.transport.handle_async_request(request)


type ConnectionKey = tuple[str, int, str, str]


class Connections:
    """Reuse only within one owner, policy revision, project and connection."""

    def __init__(self) -> None:
        self.entries: dict[
            ConnectionKey,
            tuple[httpx.AsyncBaseTransport, int, asyncio.TimerHandle | None],
        ] = {}
        self.closing: set[asyncio.Task[None]] = set()

    def expire(self, key: ConnectionKey) -> None:
        socket, _, handle = self.entries.pop(key)
        if handle:
            handle.cancel()
        task = asyncio.create_task(socket.aclose())
        self.closing.add(task)
        task.add_done_callback(self.closing.discard)

    def release(self, key: ConnectionKey) -> None:
        transport, count, _ = self.entries[key]
        count -= 1
        timer = (
            None
            if count
            else asyncio.get_running_loop().call_later(30, self.expire, key)
        )
        self.entries[key] = transport, count, timer

    def borrow(
        self,
        stack: AsyncExitStack,
        key: ConnectionKey,
        provider: Provider,
        tls: SSLContext,
    ) -> httpx.AsyncBaseTransport | None:
        if key not in self.entries:
            if len(self.entries) >= 128:
                idle = next((k for k, (_, n, _) in self.entries.items() if not n), None)
                if idle is None:
                    return provider_transport(provider, tls, None)
                self.expire(idle)
            transport = provider_transport(provider, tls, None)
            if transport is None:
                return None
            self.entries[key] = transport, 0, None
        transport, count, timer = self.entries[key]
        if timer:
            timer.cancel()
        self.entries[key] = transport, count + 1, None
        stack.callback(self.release, key)
        return BorrowedTransport(transport)

    async def close(self) -> None:
        for key in self.entries.copy():
            self.expire(key)
        if self.closing:
            await asyncio.gather(*self.closing, return_exceptions=True)
