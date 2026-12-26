"""Settings rejected at save time must not become live routing policies."""

import pytest
from config.settings import (
    Alias,
    Check,
    CircuitBreaker,
    EncryptionSettings,
    Profile,
    Provider,
    Settings,
)
from pydantic import ValidationError

CHAT = {"connection": "one", "model": "chat"}
BACKUP = {"connection": "two", "model": "backup"}
ACCOUNT = {"connection": "one", "catalog": True}
REMOTE = {"base_url": "https://provider.example/v1"}


@pytest.mark.parametrize("duration", ["0", "-1", "1.5", "03", "٢", "1" * 17])
def test_subscription_window_is_an_unambiguous_positive_minute_count(duration):
    with pytest.raises(ValidationError, match="positive whole minutes"):
        Profile(quota_caps={duration: 50})


def test_configuration_rejects_invalid_secrets_and_inconsistent_provider_options():
    with pytest.raises(
        ValidationError, match="Invalid CREDENTIAL_ENCRYPTION_KEY"
    ) as error:
        EncryptionSettings(credential_encryption_key="private-value")
    assert "private-value" not in str(error.value)
    with pytest.raises(ValidationError, match="Maximum cooldown"):
        CircuitBreaker(cooldown_seconds=60, max_cooldown_seconds=59)
    with pytest.raises(ValidationError, match="Video requires"):
        Provider(**REMOTE, video_generation=True)


def test_response_checks_validate_comparison_sources_and_bounds():
    with pytest.raises(ValidationError, match="source pointer"):
        Check(path="/value", operator="equals_field")
    for value in ("x" * 257, float("inf")):
        with pytest.raises(ValidationError, match="Invalid comparison value"):
            Check(path="/value", operator="equals", value=value)
    assert Check(path="/value", operator="equals", value="x" * 256).value == "x" * 256


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"targets": [{**CHAT, "catalog": True}]}, "Catalog selection requires"),
        ({"targets": [{"connection": "one"}]}, "Select a model"),
        ({"targets": [{**CHAT, "model": "/chat"}]}, "Invalid model ID"),
        ({"targets": [{**CHAT, "enabled": False}]}, "Enable at least one target"),
        (
            {"retry_on": ["server_error", "server_error"]},
            "each failover condition once",
        ),
        ({"require_primary": True}, "primary needs failover"),
        ({"weighted_fallbacks": True}, "Weighted fallbacks require failover"),
        (
            {
                "strategy": "failover",
                "require_primary": True,
                "targets": [CHAT, {**BACKUP, "weight": 2}],
            },
            "weighted fallbacks or require",
        ),
        ({"targets": [ACCOUNT]}, "specific model"),
        (
            {"strategy": "canary", "targets": [CHAT, {**BACKUP, "enabled": False}]},
            "active control and candidate",
        ),
        (
            {
                "targets": [{**CHAT, "reasoning_effort": "high"}],
                "reasoning_effort": "low",
            },
            "individual targets",
        ),
        (
            {"allow_reasoning": False, "reasoning_effort": "low"},
            "Reasoning effort is disabled",
        ),
        ({"task_only": True}, "classification requires intent"),
        ({"send_schema": True}, "Set an output schema"),
        (
            {"structured_output": "deny", "output_schema": {"type": "object"}},
            "Allow structured output",
        ),
        ({"web_search": "deny", "require_search": True}, "Search policy conflict"),
        ({"max_web_operations": 0, "web_search": "enable"}, "Search policy conflict"),
        ({"evaluator": {**CHAT, "criteria": " "}}, "Invalid evaluator"),
        ({"task_rules": {"code": ["out-of-scope"]}}, "Invalid task rule"),
        ({"max_attempts": 2}, "Escalation requires validation"),
        (
            {"strategy": "intent", "decision": {**CHAT, "model": "hidden\n"}},
            "Invalid decision model",
        ),
        (
            {"strategy": "intent", "decision": CHAT, "routine_tiebreak": "other"},
            "eligible model",
        ),
        ({"strategy": "custom"}, "metric weights"),
    ],
)
def test_invalid_alias_policy_is_rejected_before_routing(changes, reason):
    with pytest.raises(ValidationError, match=reason):
        Alias.model_validate({"targets": [CHAT], **changes})


def test_task_expansion_enforces_the_limit_after_expanding_each_catalog():
    order = [f"model-{i}" for i in range(32)]
    accounts = [{"connection": f"account-{i}", "catalog": True} for i in range(17)]

    def policy(targets):
        return Alias.model_validate(
            {"strategy": "fastest", "targets": targets, "task_rules": {"code": order}}
        )

    alias = policy(accounts[:16])
    results = alias.for_task("code")
    assert len(results.targets) == 512
    assert results.targets[0].model == order[0]
    assert results.targets[-1].model == order[-1]
    with pytest.raises(ValidationError, match="Too many task targets"):
        policy(accounts)


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"accounts": {"codex": {}}}, "Connection names must be unique"),
        ({"providers": {"codex": REMOTE}}, "codex is reserved"),
        (
            {
                "aliases": {
                    "judge": {
                        "targets": [CHAT],
                        "evaluator": {
                            "connection": "missing",
                            "model": "m",
                            "criteria": "Check",
                        },
                    }
                }
            },
            "chat model for evaluation",
        ),
        ({"aliases": {"add": {"targets": [CHAT]}}}, "Reserved alias name"),
        (
            {"accounts": {}, "projects": {"app": {"providers": ["codex"]}}},
            "Codex access requires accounts",
        ),
        ({"projects": {"app": {"providers": ["absent"]}}}, "Unknown provider"),
        (
            {"projects": {"app": {"providers": ["codex", "codex"]}}},
            "Duplicate provider",
        ),
    ],
)
def test_workspace_references_cannot_escape_declared_connections(overrides, reason):
    with pytest.raises(ValidationError, match=reason):
        Settings.model_validate(
            {"accounts": {"one": {}}, "projects": {"app": {}}, **overrides}
        )


def test_task_rule_cannot_bypass_a_child_model_pin():
    aliases = {
        "child": {"targets": [CHAT]},
        "parent": {"targets": [{"alias": "child"}], "task_rules": {"code": ["other"]}},
    }
    config = {"accounts": {"one": {}}, "projects": {"app": {}}, "aliases": aliases}
    with pytest.raises(ValidationError, match="No target matches the task"):
        Settings.model_validate(config)
    aliases["parent"]["task_rules"]["code"] = ["chat"]
    valid = Settings.model_validate(config)
    assert valid.aliases["parent"].for_task("code").models == ["chat"]
