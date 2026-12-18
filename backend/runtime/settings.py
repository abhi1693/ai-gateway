from ipaddress import ip_address, ip_network
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Profile(Strict):
    auth: Literal["chatgpt", "api"] = "chatgpt"
    home_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    encrypted_key: str | None = Field(default=None, repr=False)


def private_endpoint(host: str) -> bool:
    try:
        address = ip_address(host)
    except ValueError:
        # Only local service names. Operators must control DNS and egress policy.
        return (host.isidentifier() and host.isascii()) or host.endswith(
            (".svc.cluster.local", ".internal", ".lan", ".home.arpa")
        )
    return address.is_loopback or any(
        address in ip_network(net)
        for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
    )


class Provider(Strict):
    provider_id: Name | None = None
    oauth: Literal["gemini", "xai", "openrouter"] | None = None
    base_url: str
    allow_private_http: bool = False
    token_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    concurrency: int = Field(default=8, ge=1, le=256)

    @model_validator(mode="after")
    def endpoint(self):
        url = urlsplit(self.base_url)
        if (
            not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or url.port == 0
            or "\\" in self.base_url
            or any(c.isspace() for c in self.base_url)
        ):
            raise ValueError(
                "Expected a fixed provider base URL without credentials or parameters"
            )
        if url.scheme == "http" and self.allow_private_http:
            # Workspace URLs use destination checks on save and every request.
            if not self.provider_id and not private_endpoint(url.hostname):
                raise ValueError("Plain HTTP is restricted to keyless local inference")
        elif url.scheme != "https":
            raise ValueError("Provider requires HTTPS")
        return self


class Project(Strict):
    pin: Name | None = None
    providers: list[Name] = Field(default_factory=list)
    codex: bool = False
    concurrency: int = Field(default=4, ge=1, le=64)
    requests_per_minute: int = Field(default=60, ge=1, le=10000)
    max_tokens: int = Field(default=4096, ge=1, le=131072)


class FeatureFlags(Strict):
    structured_output: bool | None = None
    web_search: bool | None = None
    streaming: bool | None = None
    reasoning_effort: bool | None = None


FEATURE_DEFAULTS = FeatureFlags(
    structured_output=True,
    web_search=False,
    streaming=True,
    reasoning_effort=True,
)


class FeaturePolicy(Strict):
    defaults: FeatureFlags = Field(default_factory=FeatureFlags)
    models: dict[str, FeatureFlags] = Field(default_factory=dict, max_length=4096)

    def effective(self, model, pool: FeatureFlags | None = None):
        flags = FEATURE_DEFAULTS.model_dump()
        if pool:
            flags.update(pool.model_dump(exclude_none=True))
        flags.update(self.defaults.model_dump(exclude_none=True))
        if model in self.models:
            flags.update(self.models[model].model_dump(exclude_none=True))
        # Pool denials apply to every member, including explicit model allows.
        if pool:
            for key, allowed in pool.model_dump(exclude_none=True).items():
                if not allowed:
                    flags[key] = False
        return flags


class Settings(Strict):
    pool_features: dict[Name, FeatureFlags] = Field(default_factory=dict)
    pools: dict[Name, list[Name]] = Field(default_factory=dict, max_length=64)
    features: dict[Name, FeaturePolicy] = Field(default_factory=dict)
    accounts: dict[Name, Profile] = Field(default_factory=dict, max_length=64)
    providers: dict[Name, Provider] = Field(default_factory=dict, max_length=64)
    projects: dict[Name, Project] = Field(min_length=1)
    auto_reset: bool = False

    def routing_targets(self, sources, headers):
        # Callers pass only connections authorized for the project and token.
        membership = {
            member: "pool/" + name
            for name, group in self.pools.items()
            for member in group
        }
        if not headers:
            return {n: membership.get(n, n) for n in sources}
        if len(headers) != 1:
            raise ValueError("Choose one route")
        selected = headers[0]
        if selected in sources:
            return {selected: selected}
        group = {n: selected for n in sources if membership.get(n) == selected}
        if not group:
            raise ValueError("Unknown route")
        return group

    @model_validator(mode="after")
    def validate_routes(self):
        from providers import definition

        if set(self.accounts).intersection(self.providers) or "codex" in self.accounts:
            raise ValueError("Connection names must be unique and cannot use codex")
        if "codex" in self.providers:
            raise ValueError("codex is reserved for the account pool")
        if self.pool_features.keys() - self.pools.keys():
            raise ValueError("Unknown pool")
        members = set()
        for pool_name, group in self.pools.items():
            if pool_name == "add":
                raise ValueError("Reserved pool name")
            if len(group) < 2:
                raise ValueError("Choose at least two connections")
            kinds = set()
            for name in group:
                if name in members:
                    raise ValueError("Connection already pooled")
                members.add(name)
                if name in self.accounts:
                    kinds.add(("codex", self.accounts[name].auth))
                elif name in self.providers:
                    p = self.providers[name]
                    kinds.add(
                        ("http", p.provider_id or definition(p.base_url).id, p.oauth)
                    )
                else:
                    raise ValueError("Unknown pool member")
            if len(kinds) != 1:
                raise ValueError("Pool members must use the same provider")
        for project in self.projects.values():
            uses_codex = project.codex or "codex" in project.providers
            if project.pin and (not uses_codex or project.pin not in self.accounts):
                raise ValueError("Unknown or disabled pinned account")
            if uses_codex and not self.accounts:
                raise ValueError("Codex access requires accounts")
            if set(project.providers).difference(self.providers, {"codex"}):
                raise ValueError("Unknown provider")
            if len(set(project.providers)) != len(project.providers):
                raise ValueError("Duplicate provider")
        return self


class Environment(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )


class DatabaseSettings(Environment):
    pghost: str = Field(default="postgres", min_length=1)
    pgport: int = Field(default=5432, ge=1, le=65535)
    pguser: str = Field(default="ai_router", min_length=1)
    pgdatabase: str = Field(default="ai_router", min_length=1)
    db_password: SecretStr = Field(min_length=1)


class EncryptionSettings(Environment):
    credential_encryption_key: SecretStr

    @model_validator(mode="after")
    def check_key(self):
        from cryptography.fernet import Fernet

        try:
            Fernet(self.credential_encryption_key.get_secret_value())
        except (ValueError, TypeError):
            raise ValueError("Invalid CREDENTIAL_ENCRYPTION_KEY") from None
        return self


class RuntimeSettings(Environment):
    codex_home: str = "/var/lib/codex"
    rust_log: str = "warn"
