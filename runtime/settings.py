import tomllib
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")]
Alias = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Profile(Strict):
    auth: Literal["chatgpt", "api"] = "chatgpt"
    api_key_file: str | None = None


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
    base_url: str
    api_key_file: str | None = None
    ca_file: str | None = None
    allow_private_http: bool = False
    token_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    models: dict[Alias, Annotated[str, Field(min_length=1, max_length=256)]] = Field(
        min_length=1
    )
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
            if self.api_key_file or self.ca_file or not private_endpoint(url.hostname):
                raise ValueError("Plain HTTP is restricted to keyless local inference")
        elif url.scheme != "https":
            raise ValueError("Provider requires HTTPS")
        return self


class Project(Strict):
    token_file: str
    pin: Name | None = None
    models: list[Alias] = Field(default_factory=list)
    codex: bool = False
    concurrency: int = Field(default=4, ge=1, le=64)
    requests_per_minute: int = Field(default=60, ge=1, le=10000)
    max_tokens: int = Field(default=4096, ge=1, le=131072)


class Settings(Strict):
    accounts: dict[Name, Profile] = Field(default_factory=dict, max_length=64)
    codex_models: dict[Alias, Alias] = Field(default_factory=dict)
    providers: dict[Name, Provider] = Field(default_factory=dict, max_length=64)
    projects: dict[Name, Project] = Field(min_length=1)
    auto_reset: bool = True
    cert: str = Field(min_length=1)
    key: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_routes(self):
        aliases = [
            alias for provider in self.providers.values() for alias in provider.models
        ]
        aliases.extend(self.codex_models)
        if self.codex_models and not self.accounts:
            raise ValueError("Codex models require accounts")
        if len(set(aliases)) != len(aliases):
            raise ValueError("Each alias must belong to exactly one provider")
        for project in self.projects.values():
            if project.pin and (
                not (
                    project.codex or set(project.models).intersection(self.codex_models)
                )
                or project.pin not in self.accounts
            ):
                raise ValueError("Unknown or disabled pinned account")
            if project.codex and not self.accounts:
                raise ValueError("Codex access requires accounts")
            if not project.codex and not project.models:
                raise ValueError("Project must explicitly enable models or Codex")
            if set(project.models).difference(aliases):
                raise ValueError("Unknown model alias")
        if any(a.auth == "api" and not a.api_key_file for a in self.accounts.values()):
            raise ValueError("API mode requires a mounted key")
        return self

    @classmethod
    def load(cls, path):
        return cls.model_validate(tomllib.loads(Path(path).read_text()))
