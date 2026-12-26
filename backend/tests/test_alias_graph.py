"""Policy composition for nested workspace aliases."""

from types import SimpleNamespace

import pytest
from config.settings import MAX_DEPTH, MAX_LEAVES, Alias
from inference import alias_graph as graph

A = {"connection": "a", "model": "m"}
B = {"connection": "b", "model": "m"}
ROOT = {"alias": "workers"}


def alias(*targets, **options):
    if len(targets) > 1:
        options.setdefault("strategy", "failover")
    return Alias(targets=list(targets) or [A], **options)


def test_conflicting_alias_policies_are_rejected_before_routing():
    for parent, child, reason in (
        (
            {"search_provider": "provider"},
            {"search_provider": "searxng"},
            "search providers",
        ),
        ({"require_search": True}, {"max_searches": 0}, "search requirements"),
        ({"max_web_operations": 0}, {"web_search": "enable"}, "search requirements"),
        ({"web_search": "deny"}, {"require_search": True}, "search requirements"),
        (
            {"structured_output": "deny"},
            {"output_schema": {"type": "integer"}},
            "validation requirements",
        ),
    ):
        outer = alias(ROOT, **parent)
        inner = alias(**child)
        with pytest.raises(graph.GraphError, match=reason):
            graph.combine(outer, inner)


@pytest.mark.parametrize("parent_denies", [True, False])
def test_empty_json_schema_still_requires_structured_output_permission(parent_denies):
    policy = alias(structured_output="deny")
    schema = alias(output_schema={})
    parent, child = (policy, schema) if parent_denies else (schema, policy)
    with pytest.raises(graph.GraphError, match="validation requirements"):
        graph.combine(parent, child)


def test_nested_schema_is_enforced_and_child_retry_causes_can_only_narrow():
    parent = alias(
        ROOT, retry_on=["connection_error", "server_error"], max_output_tokens=4096
    )
    child = alias(
        retry_on=["server_error", "empty_response"],
        output_schema={"type": "integer"},
        max_output_tokens=8192,
    )
    result = graph.combine(parent, child)
    assert result.retry_on == ["server_error"]
    assert result.max_output_tokens == 4096
    assert result.output_validator.is_valid(14)
    assert not result.output_validator.is_valid("14")
    assert parent.output_schema is None
    assert graph.combine(alias(ROOT), child).retry_on == child.retry_on


def test_rollouts_must_be_on_the_root_even_when_the_child_is_cached():
    workers = alias(A, B, strategy="canary", trial_percent=10)
    aliases = {"workers": workers, "entry": alias(ROOT)}
    with pytest.raises(graph.GraphError, match="entry alias"):
        graph.validate(aliases)


def test_previously_counted_subtrees_still_contribute_to_maximum_depth():
    aliases = {"child0": alias()}
    for i in range(1, MAX_DEPTH):
        aliases[f"child{i}"] = alias({"alias": f"child{i-1}"})
    graph.validate(aliases)
    aliases["root"] = alias({"alias": f"child{MAX_DEPTH-1}"})
    with pytest.raises(graph.GraphError, match="levels"):
        graph.validate(aliases)


def test_expansion_limits_apply_to_validation_and_runtime():
    workers = alias(*[{"connection": "a", "model": f"m{i}"} for i in range(MAX_LEAVES)])
    aliases = {"workers": workers, "entry": alias(ROOT, B)}
    graph.validate({"workers": workers})
    with pytest.raises(graph.GraphError, match="expand to at most"):
        graph.validate(aliases)
    with pytest.raises(graph.GraphError, match="Too many expanded"):
        graph.leaves(SimpleNamespace(aliases=aliases), aliases["entry"])


def test_disabled_branches_are_retained_for_editing_but_never_routed():
    cfg = SimpleNamespace(aliases={"workers": alias(enabled=False)})
    root = alias(ROOT, B)
    assert [t.connection for t in graph.leaves(cfg, root)] == ["b"]
    assert [t.connection for t in graph.leaves(cfg, root, include_disabled=True)] == [
        "a",
        "b",
    ]
    assert not graph.leaves(cfg, cfg.aliases["workers"])


@pytest.mark.parametrize(
    "policy", [{"reasoning_effort": "low"}, {"allow_reasoning": False}]
)
def test_conflicting_reasoning_constraints_preserve_the_eligible_sibling(policy):
    cfg = SimpleNamespace(aliases={"workers": alias(reasoning_effort="high")})
    result = graph.leaves(cfg, alias(ROOT, B, **policy))
    assert [(t.connection, t.positions) for t in result] == [("b", (1,))]


def test_missing_connection_on_a_stale_target_is_a_graph_error():
    root = alias()
    target = root.targets[0].model_copy(update={"connection": None})
    broken = root.model_copy(update={"targets": [target]})
    cfg = SimpleNamespace(aliases={})
    with pytest.raises(graph.GraphError, match="connection"):
        graph.leaves(cfg, broken)
