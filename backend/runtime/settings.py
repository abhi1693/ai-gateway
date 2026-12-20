from functools import cached_property
from ipaddress import ip_address, ip_network
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, DotEnvSettingsSource, SettingsConfigDict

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


OPENAI_BASE = "https://api.openai.com/v1"
OPENROUTER_BASE = "https://openrouter.ai/api/v1"


class Provider(Strict):
    provider_id: Name | None = None
    oauth: Literal["gemini", "xai", "openrouter"] | None = None
    base_url: str
    allow_private_http: bool = False
    token_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    concurrency: int = Field(default=8, ge=1, le=256)
    video_generation: bool = False

    @property
    def openai_api(self):
        return (
            self.provider_id in (None, "openai")
            and self.oauth is None
            and self.base_url.rstrip("/") == OPENAI_BASE
        )

    @property
    def openrouter_api(self):
        return (
            self.provider_id in (None, "openrouter")
            and self.oauth in (None, "openrouter")
            and self.base_url.rstrip("/") == OPENROUTER_BASE
        )

    @property
    def video_available(self):
        return self.openai_api or self.openrouter_api

    @model_validator(mode="after")
    def endpoint(self):
        if self.video_generation and not self.video_available:
            raise ValueError(
                "Video requires the official OpenAI or OpenRouter endpoint."
            )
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
    image_generation: bool | None = None
    image_editing: bool | None = None
    image_references: bool | None = None
    image_mask: bool | None = None
    structured_output: bool | None = None
    web_search: bool | None = None
    streaming: bool | None = None
    reasoning_effort: bool | None = None


FEATURE_DEFAULTS = FeatureFlags(
    image_generation=True,
    image_editing=True,
    image_references=True,
    image_mask=True,
    structured_output=True,
    web_search=True,
    streaming=True,
    reasoning_effort=True,
)


class AccountDefaults(Strict):
    revision: int
    flags: FeatureFlags
    video_generation: bool | None = None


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


class Weights(Strict):
    quality: int = Field(ge=0, le=100)
    cost: int = Field(ge=0, le=100)
    latency: int = Field(ge=0, le=100)
    reliability: int = Field(ge=0, le=100)
    throughput: int = Field(ge=0, le=100)

    @model_validator(mode="after")
    def total(self):
        if sum(self.model_dump().values()) != 100:
            raise ValueError("Weights must add up to 100")
        return self


class DecisionModel(Strict):
    connection: Name
    model: str = Field(min_length=1, max_length=256)


Effort = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
Pointer = Annotated[
    str, Field(max_length=256, pattern=r"^(?:/(?:[^~/\x00-\x1f]|~[01])*)*$")
]


class Step(Strict):
    model: str = Field(min_length=1, max_length=256)
    reasoning_effort: Effort | None = None


class Check(Strict):
    path: Pointer
    operator: Literal[
        "exists",
        "equals",
        "contains",
        "equals_field",
        "matches_input",
        "grounded_in",
        "subset_of",
    ]
    source: Pointer | None = None
    value: str | int | float | bool | None = None

    @model_validator(mode="after")
    def valid(self):
        from math import isfinite

        if (
            self.operator
            in {"equals_field", "matches_input", "grounded_in", "subset_of"}
        ) != (self.source is not None):
            raise ValueError("Select a source pointer for a comparison")
        if (
            isinstance(self.value, str)
            and len(self.value) > 256
            or isinstance(self.value, float)
            and not isfinite(self.value)
        ):
            raise ValueError("Invalid comparison value")
        return self


class Evaluator(DecisionModel):
    criteria: str = Field(min_length=1, max_length=1024)


Failure = Literal[
    "empty_output",
    "incomplete_output",
    "invalid_json_object",
    "schema_mismatch",
    "search_missing",
    "check_failed",
    "evaluation_failed",
]


class RequestLimits(Strict):
    """Optional call-specific limits can only tighten a saved route."""

    max_calls: int | None = Field(default=None, ge=1, le=7)
    max_tokens_per_call: int | None = Field(default=None, ge=1, le=10**9)
    max_searches: int | None = Field(default=None, ge=0, le=1000)
    max_total_tokens: int | None = Field(default=None, ge=1, le=10**9)
    max_web_operations: int | None = Field(default=None, ge=0, le=1000)
    deadline_ms: int | None = Field(default=None, ge=100, le=3600000)


class Route(RequestLimits):
    image_generation: bool = True
    image_editing: bool = True
    image_references: bool = True
    image_mask: bool = True
    description: str = Field(default="", max_length=512)
    trial_percent: int = Field(default=0, ge=0, le=50)
    reasoning_effort: Effort | None = None
    steps: list[Step] = Field(default_factory=list, max_length=32)
    task_only: bool = False
    streaming: bool = True
    structured_output: Literal["allow", "require", "deny"] = "allow"
    web_search: Literal["allow", "enable", "deny"] = "allow"
    output_schema: dict | None = None
    send_schema: bool = False
    checks: list[Check] = Field(default_factory=list, max_length=16)
    evaluator: Evaluator | None = None
    escalate_on: list[Failure] | None = Field(default=None, max_length=7)
    max_output_tokens: int | None = Field(default=None, ge=1, le=131072)
    quota_reserve_pct: int = Field(default=0, ge=0, le=99)
    concurrency: int | None = Field(default=None, ge=1, le=256)
    strict_limits: bool = False
    task_rules: dict[str, list[str]] = Field(default_factory=dict, max_length=32)
    decision_cache_seconds: int = Field(default=0, ge=0, le=86400)
    validate_output: bool = False
    require_search: bool = False
    max_attempts: int = Field(default=1, ge=1, le=3)
    min_quality: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    decision: DecisionModel | None = None
    connections: list[Name] = Field(default_factory=list, max_length=128)
    pools: list[Name] = Field(default_factory=list, max_length=64)
    models: list[str] = Field(default_factory=list, max_length=512)
    strategy: Literal[
        "strict",
        "canary",
        "ordered",
        "intent",
        "balanced",
        "lowest_cost",
        "fastest",
        "highest_quality",
        "highest_throughput",
        "custom",
    ] = "balanced"
    weights: Weights | None = None
    max_cost_usd: float | None = Field(
        default=None, ge=0, le=100000, allow_inf_nan=False
    )
    max_latency_ms: int | None = Field(default=None, gt=0, le=3600000)
    min_success_pct: float | None = Field(
        default=None, ge=0, le=100, allow_inf_nan=False
    )
    min_context: int | None = Field(default=None, gt=0, le=10**10)
    prefer_subscriptions: bool = False
    routine_tiebreak: str | None = Field(default=None, min_length=1, max_length=256)
    fallback_model: str | None = Field(default=None, min_length=1, max_length=256)

    @cached_property
    def output_validator(self):
        # Bound to this configuration revision. Never retain caller schemas.
        from contracts import compile_schema

        return compile_schema(self.output_schema)

    @model_validator(mode="after")
    def valid(self):
        if self.steps:
            models = list(dict.fromkeys(s.model for s in self.steps))
            if self.strategy not in ("ordered", "strict", "canary") or (
                self.models and self.models != models
            ):
                raise ValueError("Steps must follow the route's model order")
            if len(
                {
                    (s.model, s.reasoning_effort or self.reasoning_effort)
                    for s in self.steps
                }
            ) != len(self.steps):
                raise ValueError("Duplicate model and effort")
            self.models = models
        if self.strategy == "canary":
            if len(self.ordered_steps()) < 2 or self.task_rules:
                raise ValueError(
                    "Controlled rollout needs control and candidate steps without task overrides"
                )
        elif self.trial_percent:
            raise ValueError("Traffic splitting requires a controlled rollout")
        if self.strategy in ("ordered", "strict") and not self.models:
            raise ValueError("Ordered routes require models")
        if (self.task_only or self.decision_cache_seconds) and not self.decision:
            raise ValueError("Task classification requires intent")
        if self.output_schema is not None:
            _ = self.output_validator
        if self.send_schema and self.output_schema is None:
            raise ValueError("Set an output schema before enabling generation")
        if self.structured_output == "deny" and (
            self.output_schema is not None or self.checks
        ):
            raise ValueError("Allow structured output to enable JSON checks")
        if (
            self.web_search == "deny"
            and self.require_search
            or (self.max_web_operations == 0 or self.max_searches == 0)
            and (self.require_search or self.web_search == "enable")
        ):
            raise ValueError("Search policy conflict")
        if self.evaluator and (
            not self.evaluator.model.isprintable()
            or not self.evaluator.criteria.strip()
        ):
            raise ValueError("Invalid evaluator")
        for task, order in self.task_rules.items():
            if (
                not task.strip()
                or len(task) > 2048
                or not 1 <= len(order) <= 32
                or len(set(order)) != len(order)
                or any(
                    not m.isprintable()
                    or not 1 <= len(m) <= 256
                    or (self.models and m not in self.models)
                    for m in order
                )
            ):
                raise ValueError("Invalid task rule or model order")
        if self.max_attempts > 1 and not (
            self.validate_output
            or self.structured_output == "require"
            or self.require_search
            or self.output_schema is not None
            or self.checks
            or self.evaluator
        ):
            raise ValueError("Escalation requires validation")
        if (self.strategy == "intent") != (self.decision is not None):
            raise ValueError("Intent routes require an explicit decision model")
        if self.decision and not self.decision.model.isprintable():
            raise ValueError("Invalid decision model")
        if self.routine_tiebreak is not None and (
            not self.decision
            or not self.routine_tiebreak.isprintable()
            or (self.models and self.routine_tiebreak not in self.models)
        ):
            raise ValueError("Choose an eligible model for routine ties")
        if self.fallback_model is not None and (
            self.strategy not in {"fastest", "highest_throughput"}
            or not self.fallback_model.isprintable()
            or (self.models and self.fallback_model not in self.models)
        ):
            raise ValueError(
                "Choose a permitted fallback model for a performance route"
            )
        if not self.connections and not self.pools:
            raise ValueError("Choose connections or pools")
        if (self.strategy == "custom") != (self.weights is not None):
            raise ValueError("Only custom routes require weights")
        if any(
            len(set(v)) != len(v) for v in (self.connections, self.pools, self.models)
        ):
            raise ValueError("Duplicate route entry")
        if any(not m.isprintable() or not 1 <= len(m) <= 256 for m in self.models):
            raise ValueError("Invalid model")
        return self

    def for_task(self, task):
        if task not in self.task_rules:
            return self
        return self.model_copy(
            update={
                "strategy": "ordered",
                "models": self.task_rules[task],
                "steps": [],
                "weights": None,
                "fallback_model": None,
                "task_only": False,
                "decision": None,
                "routine_tiebreak": None,
                "task_rules": {},
                "decision_cache_seconds": 0,
            }
        )

    def ordered_steps(self):
        return self.steps or [Step(model=m) for m in self.models]

    def rollout(self, candidate):
        if self.strategy != "canary":
            return self
        stable, alternate, *fallback = self.ordered_steps()
        # The candidate is never an implicit fallback in the control arm.
        steps = ([alternate, stable] if candidate else [stable]) + fallback
        return self.model_copy(
            update={
                "strategy": "ordered",
                "trial_percent": 0,
                "steps": steps,
                "models": list(dict.fromkeys(s.model for s in steps)),
            }
        )

    def targets(self, groups):
        return [(n, n) for n in self.connections] + [
            (n, "pool/" + group) for group in self.pools for n in groups[group]
        ]


class Settings(Strict):
    routes: dict[Name, Route] = Field(default_factory=dict, max_length=128)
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
        for route_name, route in self.routes.items():
            if route.evaluator:
                name = route.evaluator.connection
                provider = self.providers.get(name)
                if name not in self.accounts and (
                    not provider
                    or definition(provider.base_url, provider.provider_id).id
                    == "typesafe"
                ):
                    raise ValueError("Choose a chat model for evaluation")
            if route.decision and route.decision.connection not in {
                *self.providers,
                *self.accounts,
            }:
                raise ValueError("Unknown decision connection")
            if route_name == "add" or set(route.pools) - self.pools.keys():
                raise ValueError("Reserved route name or unknown pool")
            for name, _ in route.targets(self.pools):
                if name in self.accounts:
                    continue
                p = self.providers.get(name)
                if not p or definition(p.base_url, p.provider_id).id == "typesafe":
                    raise ValueError("Routes require chat connections")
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


# Read .env once at process startup. The live OS environment retains precedence.
_DOTENV = DotEnvSettingsSource(
    BaseSettings, env_file=".env", env_file_encoding="utf-8"
).env_vars


class Environment(BaseSettings):
    model_config = SettingsConfigDict(
        extra="ignore",
        hide_input_in_errors=True,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        dotenv_settings.env_vars = _DOTENV
        return init_settings, env_settings, dotenv_settings


class DatabaseSettings(Environment):
    pghost: str = Field(default="postgres", min_length=1)
    pgport: int = Field(default=5432, ge=1, le=65535)
    pguser: str = Field(default="ai_gateway", min_length=1)
    pgdatabase: str = Field(default="ai_gateway", min_length=1)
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
    log_level: Literal["INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["text", "json"] = "text"
    codex_home: str = "/var/lib/codex"
    rust_log: str = "warn"


class JobSettings(Environment):
    jobs_concurrency: int = Field(default=2, ge=1, le=32)
    jobs_max_pending: int = Field(default=100, ge=1, le=10000)
    jobs_queue_ttl_seconds: int = Field(default=900, ge=5, le=86400)
    jobs_result_ttl_seconds: int = Field(default=3600, ge=5, le=86400)


class MonitoringSettings(Environment):
    metrics_token: SecretStr = SecretStr("")
    otel_exporter_otlp_traces_endpoint: str = ""
    otel_traces_sampler_arg: float = Field(default=0.1, ge=0, le=1)

    @model_validator(mode="after")
    def validate_monitoring(self):
        token = self.metrics_token.get_secret_value()
        if token and (
            len(token) < 32
            or not token.isascii()
            or not token.isprintable()
            or any(c.isspace() for c in token)
        ):
            raise ValueError(
                "METRICS_TOKEN needs at least 32 non-space ASCII characters"
            )
        endpoint = self.otel_exporter_otlp_traces_endpoint
        if endpoint:
            url = urlsplit(endpoint)
            if (
                not url.hostname
                or url.username is not None
                or url.password is not None
                or url.query
                or url.fragment
                or url.port == 0
                or "\\" in endpoint
                or any(c.isspace() for c in endpoint)
                or not (
                    url.scheme == "https"
                    or (url.scheme == "http" and private_endpoint(url.hostname))
                )
            ):
                raise ValueError(
                    "Expected a trusted OTLP HTTP endpoint without credentials or query parameters"
                )
        return self
