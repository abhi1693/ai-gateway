"""Failed or incompatible candidates must be excluded before dispatch."""

from types import SimpleNamespace

import pytest
from config.settings import Profile, Provider
from inference.eligibility import UNSUPPORTED_REQUEST, CandidateChecks
from protocols.registry import Native
from providers import Capabilities
from test_routing import DATA, config


def blocked(
    options, caps, *, alias=None, native=None, failed=False, subscription=False
):
    cfg = config(**(alias or {}))
    if subscription:
        cfg.accounts["member"] = Profile()
    if native:
        cfg.providers["a"] = Provider(
            provider_id="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        )
    checks = CandidateChecks(
        cfg=cfg,
        active={"a": 0},
        limits={},
        cooling={},
        max_tokens=1024,
        dimensions=(),
        budgeted=False,
        failed_targets={("a", "m")} if failed else set(),
        has_schema=False,
        support_for=lambda *_: caps,
        native=native,
    )
    return checks.blocked(
        "member" if subscription else "a", "m", {**DATA, **options}, cfg.aliases["test"]
    )


def test_embedding_cannot_repeat_a_failed_connection():
    options = {"_embedding": SimpleNamespace(token_ids=False)}
    assert blocked(options, Capabilities(), failed=True) == "Already failed"


def test_unavailable_subscription_is_not_a_generic_provider_failure():
    assert blocked({}, Capabilities(), subscription=True) == "Subscription unavailable"


@pytest.mark.parametrize(
    "caps, options, alias, reason",
    [
        (Capabilities(streaming=False), {"stream": True}, {}, UNSUPPORTED_REQUEST),
        (Capabilities(), {"modalities": ["image"]}, {}, "unsupported_image_output"),
        (
            Capabilities(),
            {"modalities": ["image"]},
            {"structured_output": "require"},
            "image_requires_unstructured_alias",
        ),
        (
            Capabilities(protocol="video", outputs=("video",)),
            {"modalities": ["video"]},
            {"structured_output": "require"},
            "unsupported_video_request",
        ),
    ],
)
def test_candidate_failure_preserves_the_actionable_reason(
    caps, options, alias, reason
):
    assert blocked(options, caps, alias=alias) == reason


def test_native_requests_cannot_drop_hosted_search_or_provider_specific_options():
    native = Native("responses", {}, None)
    assert (
        blocked({"web_search_options": {}}, Capabilities(), native=native)
        == UNSUPPORTED_REQUEST
    )
    reasoning = Native("responses", {"reasoning": {"summary": "auto"}}, None)
    assert blocked({}, Capabilities(), native=reasoning) == UNSUPPORTED_REQUEST
    assert blocked({}, Capabilities(), native=native) is None
