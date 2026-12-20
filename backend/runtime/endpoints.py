"""Check user-selected destinations and pin each outbound connection to a checked IP."""

import asyncio
import socket
from ipaddress import ip_address, ip_network
from urllib.parse import urlsplit

import httpx
from pydantic import Field, field_validator
from settings import Environment


class Destinations(Environment):
    provider_private_hosts: list[str] = Field(default_factory=list)
    provider_endpoint_allowlist: list[str] = Field(default_factory=list)
    pghost: str = "postgres"
    pgport: int = 5432

    @field_validator("provider_private_hosts")
    @classmethod
    def valid_hosts(cls, values):
        for entry in values:
            if "/" in entry:
                ip_network(entry)
            elif not entry.strip() or any(c.isspace() for c in entry):
                raise ValueError("Expected private host, host:port or CIDR")
        return values


PRIVATE = tuple(
    ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)
BLOCKED_PORTS = {2375, 2376, 4501, 4502, 5432, *range(4600, 4664)}


def validate_url(value, config):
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


def approved_host(url, approved):
    # HTTPX omits the scheme's default port from netloc. An approval for
    # host:443 must still match HTTPS, without authorizing other ports.
    host = f"[{url.host}]" if ":" in url.host else url.host
    port = url.port or (443 if url.scheme == "https" else 80)
    allowed = {url.host, host, f"{host}:{port}"}
    return any(entry.lower() in allowed for entry in approved)


def check_address(url, address, approved):
    ip = ip_address(address)
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if (
        str(ip) in {"fd00:ec2::254", "168.63.129.16"}
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
    ):
        raise ValueError
    if any(ip in network for network in PRIVATE):
        if approved_host(url, approved):
            return
        for entry in approved:
            if "/" in entry and ip in ip_network(entry):
                return
        raise ValueError
    if not ip.is_global or url.scheme != "https":
        raise ValueError


def approved_hosts(base_url, config):
    from providers import LocalEndpoints

    hosts = list(config.provider_private_hosts)
    defaults = list(LocalEndpoints().local_provider_urls.values())
    defaults.extend(config.provider_endpoint_allowlist)
    if any(base_url == v.rstrip("/") for v in defaults):
        hosts.append(httpx.URL(base_url).netloc.decode())
    return hosts


async def validate_destination(value):
    config = Destinations()
    url = validate_url(value, config)
    try:
        ip = ip_address(url.host)
    except ValueError:
        approved = approved_hosts(value, config)
        if approved_host(url, approved):
            # Explicitly configured servers may be offline during setup.
            return
        async with asyncio.timeout(5):
            records = await asyncio.get_running_loop().getaddrinfo(
                url.host,
                url.port or (443 if url.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        if not records:
            raise ValueError
        for record in records:
            check_address(url, record[4][0], approved)
    else:
        check_address(url, ip, approved_hosts(value, config))


class CheckedTransport(httpx.AsyncHTTPTransport):
    def __init__(self, base_url, tls):
        super().__init__(verify=tls, trust_env=False)
        self.base = base_url

    async def handle_async_request(self, request):
        try:
            config = Destinations()
            url = validate_url(self.base, config)
            hosts = approved_hosts(self.base, config)
            async with asyncio.timeout(5):
                records = await asyncio.get_running_loop().getaddrinfo(
                    url.host,
                    url.port or (443 if url.scheme == "https" else 80),
                    type=socket.SOCK_STREAM,
                )
            if not records:
                raise ValueError
            addresses = [r[4][0] for r in records]
            for address in addresses:
                check_address(url, address, hosts)
        except (OSError, ValueError, httpx.InvalidURL) as exc:
            raise httpx.ConnectError(
                "Provider destination unavailable", request=request
            ) from exc
        # Keep the original Host header and TLS server name. Never resolve the name a second time.
        pinned = httpx.Request(
            request.method,
            request.url.copy_with(host=addresses[0]),
            headers=request.headers,
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": url.host},
        )
        return await super().handle_async_request(pinned)


def provider_transport(provider, tls, transport):
    if transport is not None or not provider.provider_id:
        return transport
    return CheckedTransport(provider.base_url, tls)


class BorrowedTransport(httpx.AsyncBaseTransport):
    """Clients own their headers and cookie jar. Only the verified sockets are reused."""

    def __init__(self, transport):
        self.transport = transport

    async def handle_async_request(self, request):
        return await self.transport.handle_async_request(request)


class Connections:
    """Reuse only within one owner, policy revision, project and connection."""

    def __init__(self):
        self.entries = {}
        self.closing = set()

    def expire(self, key):
        socket, _, handle = self.entries.pop(key)
        if handle:
            handle.cancel()
        task = asyncio.create_task(socket.aclose())
        self.closing.add(task)
        task.add_done_callback(self.closing.discard)

    def release(self, key):
        transport, count, _ = self.entries[key]
        count -= 1
        timer = (
            None
            if count
            else asyncio.get_running_loop().call_later(30, self.expire, key)
        )
        self.entries[key] = transport, count, timer

    def borrow(self, stack, key, provider, tls):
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

    async def close(self):
        for key in list(self.entries):
            self.expire(key)
        if self.closing:
            await asyncio.gather(*self.closing, return_exceptions=True)
