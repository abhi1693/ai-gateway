from functools import cached_property
from ipaddress import ip_address, ip_network
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from protocols.contracts import LocalValidator

Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


def validate_windows(caps: dict[str, int]) -> dict[str, int]:
    if any(
        not k.isascii() or not k.isdigit() or k.startswith("0") or len(k) > 16
        for k in caps
    ):
        raise ValueError("Window durations must be positive whole minutes")
    return caps


QuotaCaps = Annotated[
    dict[str, Annotated[int, Field(ge=1, le=100)]],
    Field(max_length=32),
    AfterValidator(validate_windows),
]


class Profile(Strict):
    quota_caps: QuotaCaps = Field(default_factory=dict)
    quota_tracking: QuotaCaps = Field(default_factory=dict)
    auth: Literal["chatgpt", "api"] = "chatgpt"
    home_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    encrypted_key: str | None = Field(default=None, repr=False)


# Only RFC 1918 and RFC 4193 ranges qualify for private provider access.
# ipaddress.is_private also includes non-routable special-use addresses.
PRIVATE_NETWORKS = tuple(
    ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


def private_endpoint(host: str) -> bool:
    try:
        address = ip_address(host)
    except ValueError:
        # Only local service names. Operators must control DNS and egress policy.
        return (host.isidentifier() and host.isascii()) or host.endswith(
            (".svc.cluster.local", ".internal", ".lan", ".home.arpa")
        )
    return address.is_loopback or any(address in net for net in PRIVATE_NETWORKS)


OPENAI_BASE = "https://api.openai.com/v1"
ANTHROPIC_BASE = "https://api.anthropic.com/v1"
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
    def openai_api(self) -> bool:
        return (
            self.provider_id in (None, "openai")
            and self.oauth is None
            and self.base_url.rstrip("/") == OPENAI_BASE
        )

    @property
    def anthropic_api(self) -> bool:
        return (
            self.provider_id in (None, "anthropic")
            and self.oauth is None
            and self.base_url.rstrip("/") == ANTHROPIC_BASE
        )

    @property
    def openrouter_api(self) -> bool:
        return (
            self.provider_id in (None, "openrouter")
            and self.oauth in (None, "openrouter")
            and self.base_url.rstrip("/") == OPENROUTER_BASE
        )

    @property
    def video_available(self) -> bool:
        return self.openai_api or self.openrouter_api

    @model_validator(mode="after")
    def endpoint(self) -> Self:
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


class CircuitBreaker(Strict):
    enabled: bool = True
    scope: Literal["model", "connection"] = "model"
    failure_threshold: int = Field(default=3, ge=1, le=100)
    cooldown_seconds: int = Field(default=30, ge=1, le=3600)
    max_cooldown_seconds: int = Field(default=300, ge=1, le=86400)
    recovery_probes: int = Field(default=1, ge=1, le=10)
    slow_call_ms: int | None = Field(default=None, ge=100, le=3600000)

    @model_validator(mode="after")
    def cooldown_range(self) -> Self:
        if self.cooldown_seconds > self.max_cooldown_seconds:
            raise ValueError("Maximum cooldown must cover the initial cooldown")
        return self


class AccountDefaults(Strict):
    circuit_breaker: CircuitBreaker | None = None
    revision: int
    flags: FeatureFlags
    video_generation: bool | None = None


class FeaturePolicy(Strict):
    circuit_breaker: CircuitBreaker | None = None
    defaults: FeatureFlags = Field(default_factory=FeatureFlags)
    models: dict[str, FeatureFlags] = Field(default_factory=dict, max_length=4096)

    def effective(self, model: str) -> dict[str, bool]:
        flags = FEATURE_DEFAULTS.model_dump()
        flags.update(self.defaults.model_dump(exclude_none=True))
        if model in self.models:
            flags.update(self.models[model].model_dump(exclude_none=True))
        return flags


class Weights(Strict):
    quality: int = Field(ge=0, le=100)
    cost: int = Field(ge=0, le=100)
    latency: int = Field(ge=0, le=100)
    reliability: int = Field(ge=0, le=100)
    throughput: int = Field(ge=0, le=100)

    @model_validator(mode="after")
    def total(self) -> Self:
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


class AliasTarget(Strict):
    connection: Name | None = None
    alias: Name | None = None
    model: str | None = Field(default=None, min_length=1, max_length=256)
    catalog: bool = False
    weight: int = Field(default=1, ge=1, le=10000)
    enabled: bool = True
    reasoning_effort: Effort | None = None

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        if bool(self.connection) == bool(self.alias):
            raise ValueError("Choose a provider account or an alias")
        if self.catalog:
            if self.model or self.alias:
                raise ValueError(
                    "Catalog selection requires an account without a model pin"
                )
        elif self.connection and not self.model:
            raise ValueError("Select a model from the account catalog")
        if self.model and (
            not self.model.isprintable()
            or self.model.startswith("/")
            or self.model.strip() != self.model
        ):
            raise ValueError("Invalid model ID")
        return self


ROTATING = {"round_robin", "weighted_round_robin"}
SEQUENTIAL = {"direct", "failover", "canary"}
MAX_DEPTH = 4
MAX_LEAVES = 512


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
    def valid(self) -> Self:
        from math import isfinite

        if (
            self.operator
            in {"equals_field", "matches_input", "grounded_in", "subset_of"}
        ) != (self.source is not None):
            raise ValueError("Select a source pointer for a comparison")
        if (isinstance(self.value, str) and len(self.value) > 256) or (
            isinstance(self.value, float) and not isfinite(self.value)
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
    """Optional call-specific limits can only tighten a saved alias."""

    max_calls: int | None = Field(default=None, ge=1, le=7)
    max_tokens_per_call: int | None = Field(default=None, ge=1, le=10**9)
    max_searches: int | None = Field(default=None, ge=0, le=1000)
    max_total_tokens: int | None = Field(default=None, ge=1, le=10**9)
    max_web_operations: int | None = Field(default=None, ge=0, le=1000)
    deadline_ms: int | None = Field(default=None, ge=100, le=3600000)


RetryCondition = Literal[
    "connection_error",
    "server_error",
    "model_unavailable",
    "upstream_failure",
    "empty_response",
]


CacheMode = Literal["exact", "deduplicate"]
CacheTTL = Annotated[int, Field(ge=1, le=86400)]
CacheID = Annotated[str, Field(pattern=r"^(local|[a-f0-9]{32})$")]


class ResponsePolicy(Strict):
    policy: Literal["inherit", "on", "off"] = "inherit"
    mode: CacheMode | None = None
    connection_id: CacheID | None = None
    ttl_seconds: CacheTTL | None = None


class PromptPolicy(Strict):
    policy: Literal["inherit", "on", "off"] = "inherit"
    allow_explicit_writes: bool | None = None


class CachePolicy(Strict):
    response: ResponsePolicy = Field(default_factory=ResponsePolicy)
    prompt: PromptPolicy = Field(default_factory=PromptPolicy)


class Alias(RequestLimits):
    cache: CachePolicy = Field(default_factory=CachePolicy)
    image_generation: bool = True
    image_editing: bool = True
    image_references: bool = True
    image_mask: bool = True
    description: str = Field(default="", max_length=512)
    trial_percent: int = Field(default=0, ge=0, le=50)
    reasoning_effort: Effort | None = None
    enabled: bool = True
    published: bool = True
    allow_reasoning: bool = True
    require_primary: bool = False
    weighted_fallbacks: bool = False
    failover_enabled: bool = True
    failover_attempts: int = Field(default=3, ge=1, le=7)
    retry_on: list[RetryCondition] | None = Field(default=None, max_length=5)
    retry_rate_limits: bool = True
    retry_ambiguous: bool = False
    session_affinity: bool = True
    task_only: bool = False
    streaming: bool = True
    structured_output: Literal["allow", "require", "deny"] = "allow"
    require_search_query: bool = False
    search_provider: Literal["provider", "searxng"] | None = None
    web_search: Literal["allow", "enable", "deny"] = "allow"
    output_schema: dict[str, Any] | None = None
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
    targets: list[AliasTarget] = Field(min_length=1, max_length=512)
    strategy: Literal[
        "direct",
        "failover",
        "round_robin",
        "weighted_round_robin",
        "canary",
        "intent",
        "balanced",
        "lowest_cost",
        "fastest",
        "highest_quality",
        "highest_throughput",
        "custom",
    ] = "direct"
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
    def output_validator(self) -> "LocalValidator":
        # Bound to this configuration revision. Never retain caller schemas.
        from protocols.contracts import compile_schema

        return compile_schema(self.output_schema)

    def _validate_targets(self) -> None:
        if self.retry_on and len(set(self.retry_on)) != len(self.retry_on):
            raise ValueError("Choose each failover condition once")
        if self.strategy == "direct" and len(self.targets) != 1:
            raise ValueError("Direct aliases have exactly one target")
        if self.strategy in ROTATING | {"failover", "canary"} and len(self.targets) < 2:
            raise ValueError("Choose at least two targets")
        if self.enabled and not any(t.enabled for t in self.targets):
            raise ValueError("Enable at least one target")

    def _validate_failover(self) -> None:
        if self.require_primary and self.strategy != "failover":
            raise ValueError("Requiring the primary needs failover")
        if self.weighted_fallbacks and self.strategy != "failover":
            raise ValueError("Weighted fallbacks require failover")
        if self.strategy == "failover" and self.targets[0].weight != 1:
            raise ValueError("Only fallback targets may be weighted in failover")
        if any(t.weight != 1 for t in self.targets):
            if self.strategy == "failover":
                self.weighted_fallbacks = True
            elif self.strategy != "weighted_round_robin":
                raise ValueError("Use weights with round-robin or failover fallbacks")
        if self.weighted_fallbacks and self.require_primary:
            raise ValueError("Choose weighted fallbacks or require the primary")

    def _validate_rollout(self) -> None:
        if self.strategy in SEQUENTIAL and any(t.catalog for t in self.targets):
            raise ValueError("Select a specific model for each account")
        if self.strategy == "canary":
            if self.task_rules or not all(t.enabled for t in self.targets[:2]):
                raise ValueError(
                    "A controlled rollout needs active control and candidate targets"
                )
        elif self.trial_percent:
            raise ValueError("Traffic splitting requires a controlled rollout")

    def _validate_reasoning(self) -> None:
        if any(t.reasoning_effort for t in self.targets) and self.reasoning_effort:
            raise ValueError(
                "Set reasoning effort on the alias or on individual targets"
            )
        if not self.allow_reasoning and (
            self.reasoning_effort or any(t.reasoning_effort for t in self.targets)
        ):
            raise ValueError("Reasoning effort is disabled")
        keys = [
            (t.connection, t.alias, t.model, t.reasoning_effort) for t in self.targets
        ]
        if len(keys) != len(set(keys)):
            raise ValueError("Duplicate target and effort")

    def _validate_output(self) -> None:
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

    def _validate_search_and_evaluator(self) -> None:
        if (self.web_search == "deny" and self.require_search) or (
            (self.max_web_operations == 0 or self.max_searches == 0)
            and (self.require_search or self.web_search == "enable")
        ):
            raise ValueError("Search policy conflict")
        if self.evaluator and (
            not self.evaluator.model.isprintable()
            or not self.evaluator.criteria.strip()
        ):
            raise ValueError("Invalid evaluator")

    def _validate_task_rules(self) -> None:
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
            self.for_task(task)

    def _validate_selection(self) -> None:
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
            raise ValueError("Intent aliases require an explicit decision model")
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
                "Choose a permitted fallback model for a performance alias"
            )
        if (self.strategy == "custom") != (self.weights is not None):
            raise ValueError("Only custom scoring requires metric weights")

    @model_validator(mode="after")
    def valid(self) -> Self:
        self._validate_targets()
        self._validate_failover()
        self._validate_rollout()
        self._validate_reasoning()
        self._validate_output()
        self._validate_search_and_evaluator()
        self._validate_task_rules()
        self._validate_selection()
        return self

    @property
    def models(self) -> list[str]:
        """An empty filter means the catalog is determined by downstream targets."""
        if any(t.model is None for t in self.targets):
            return []
        return list(dict.fromkeys(t.model for t in self.targets if t.model is not None))

    def for_task(self, task: str | None) -> "Alias":
        if task is None or task not in self.task_rules:
            return self
        # Exact rules restrict existing entries. They never introduce a new
        # account or bypass a pin imposed by another alias.
        targets = [
            t.model_copy(update={"model": model, "catalog": False, "weight": 1})
            for model in self.task_rules[task]
            for t in self.targets
            if t.model is None or t.model == model
        ]
        if len(targets) > MAX_LEAVES:
            raise ValueError("Too many task targets")
        return self.model_copy(
            update={
                "strategy": "failover",
                "targets": targets,
                "weights": None,
                "fallback_model": None,
                "task_only": False,
                "decision": None,
                "routine_tiebreak": None,
                "task_rules": {},
                "decision_cache_seconds": 0,
            }
        )

    def rollout(self, candidate: bool) -> "Alias":
        if self.strategy != "canary":
            return self
        stable, alternate, *fallback = self.targets
        return self.model_copy(
            update={
                "strategy": "failover",
                "trial_percent": 0,
                "targets": ([alternate, stable] if candidate else [stable]) + fallback,
            }
        )


DEFAULT_CATALOG_MINUTES = 60
CatalogMinutes = Annotated[int, Field(ge=1, le=1440)]


class Settings(Strict):
    model_catalog_minutes: CatalogMinutes = DEFAULT_CATALOG_MINUTES
    aliases: dict[Name, Alias] = Field(default_factory=dict, max_length=256)
    features: dict[Name, FeaturePolicy] = Field(default_factory=dict)
    accounts: dict[Name, Profile] = Field(default_factory=dict, max_length=64)
    providers: dict[Name, Provider] = Field(default_factory=dict, max_length=64)
    projects: dict[Name, Project] = Field(min_length=1)
    auto_reset: bool = False

    @staticmethod
    def routing_targets(
        sources: "Collection[str]", headers: "Sequence[str] | None"
    ) -> dict[str, str]:
        if not headers:
            return {n: n for n in sources}
        if len(headers) != 1 or headers[0] not in sources:
            raise ValueError("Unknown provider account")
        return {headers[0]: headers[0]}

    def published(self, name: str) -> "Alias | None":
        item = self.aliases.get(name)
        return item if item and item.enabled and item.published else None

    def _validate_children(self, alias_name: str, alias: Alias) -> None:
        from inference.alias_graph import GraphError, leaves

        if not any(t.alias for t in alias.targets):
            return
        if not leaves(self, alias, alias_name, include_disabled=True):
            raise GraphError("No child target matches the model and reasoning settings")
        for task in alias.task_rules:
            if not leaves(
                self, alias.for_task(task), alias_name, include_disabled=True
            ):
                raise GraphError("No target matches the task's model order")

    def _is_chat_connection(self, name: str) -> bool:
        from providers import definition

        if name in self.accounts:
            return True
        provider = self.providers.get(name)
        return (
            provider is not None
            and not definition(provider.base_url, provider.provider_id).decision_only
        )

    def _validate_connections(self, alias_name: str, alias: Alias) -> None:
        if alias.evaluator and not self._is_chat_connection(alias.evaluator.connection):
            raise ValueError("Choose a chat model for evaluation")
        if alias.decision and alias.decision.connection not in {
            *self.providers,
            *self.accounts,
        }:
            raise ValueError("Unknown decision connection")
        if alias_name == "add":
            raise ValueError("Reserved alias name")
        for target in alias.targets:
            if target.connection and not self._is_chat_connection(target.connection):
                raise ValueError("Aliases require chat connections")

    def _validate_projects(self) -> None:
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

    @model_validator(mode="after")
    def validate_aliases(self) -> Self:
        from inference.alias_graph import validate

        if set(self.accounts).intersection(self.providers) or "codex" in self.accounts:
            raise ValueError("Connection names must be unique and cannot use codex")
        if "codex" in self.providers:
            raise ValueError("codex is reserved for subscription accounts")
        validate(self.aliases)
        for alias_name, alias in self.aliases.items():
            self._validate_children(alias_name, alias)
            self._validate_connections(alias_name, alias)
        self._validate_projects()
        return self


# Read .env once at process startup. The live OS environment retains precedence.
_DOTENV = DotEnvSettingsSource(
    BaseSettings, env_file=".env", env_file_encoding="utf-8"
).env_vars


class Environment(BaseSettings):
    @classmethod
    def from_env(cls) -> Self:
        return cls()

    model_config = SettingsConfigDict(
        extra="ignore",
        hide_input_in_errors=True,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        if isinstance(dotenv_settings, DotEnvSettingsSource):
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
    def check_key(self) -> Self:
        from cryptography.fernet import Fernet

        try:
            Fernet(self.credential_encryption_key.get_secret_value())
        except (ValueError, TypeError):
            raise ValueError("Invalid CREDENTIAL_ENCRYPTION_KEY") from None
        return self


def _docs_origin(value: str) -> str:
    if not value:
        return ""
    url = AnyHttpUrl(value)
    if (
        url.username
        or url.password
        or url.path != "/"
        or url.query is not None
        or url.fragment is not None
        or "*" in value
        or "@" in value
    ):
        raise ValueError("DOCS_ORIGIN must be a single HTTP or HTTPS origin")
    return str(url).removesuffix("/")


DocsOrigin = Annotated[str, AfterValidator(_docs_origin)]


class RuntimeSettings(Environment):
    docs_origin: DocsOrigin = ""
    docs_additional_origins: list[DocsOrigin] = Field(default_factory=list)
    log_level: Literal["INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["text", "json"] = "text"
    codex_home: str = "/var/lib/codex"
    rust_log: str = "warn"


class JobSettings(Environment):
    jobs_batch_concurrency: int = Field(default=2, ge=1, le=32)
    jobs_concurrency: int = Field(default=2, ge=1, le=32)
    jobs_max_pending: int = Field(default=100, ge=1, le=10000)
    jobs_queue_ttl_seconds: int = Field(default=900, ge=5, le=86400)
    jobs_result_ttl_seconds: int = Field(default=3600, ge=5, le=86400)


class MonitoringSettings(Environment):
    metrics_token: SecretStr = SecretStr("")
    otel_exporter_otlp_traces_endpoint: str = ""
    otel_traces_sampler_arg: float = Field(default=0.1, ge=0, le=1)

    @model_validator(mode="after")
    def validate_monitoring(self) -> Self:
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
