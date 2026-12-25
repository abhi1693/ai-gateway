"""Behavior is scoped to the trusted provider, channel and exact model family."""

import pytest
from config.settings import OPENAI_BASE, OPENROUTER_BASE, Provider
from models import Capabilities, Model
from models.astra import Astra
from models.codex import CodexModel
from models.gpt import GPT
from models.gpt_image import GPTImage
from models.search import SearchGPT
from providers import definition


@pytest.mark.parametrize(
    ("name", "family"),
    [
        ("gpt-6.3-astra", Astra),
        ("gpt-6.3-astra-2026-12-01", Astra),
        ("gpt-6.3-astra-custom", GPT),
        ("gpt-image-2", GPTImage),
        ("gpt-image-2.5-flare-2026-12-01", GPTImage),
        ("gpt-image-2.6-sunburst", GPTImage),
        ("gpt-image-2-unknown", GPT),
        ("gpt-4o-mini-search-preview", SearchGPT),
    ],
)
def test_model_family_selection_is_scoped_to_official_endpoint(name, family):
    service = definition(OPENAI_BASE)
    official = Provider(base_url=OPENAI_BASE)
    custom = Provider(base_url="https://example.org/v1", provider_id="openai")
    assert type(service.model(name, provider=official)) is family
    assert type(service.model(name, provider=custom)) is Model
    assert type(definition(custom.base_url).model(name)) is Model


def test_same_id_on_different_channels_has_independent_operations():
    service = definition(OPENAI_BASE)
    name = "gpt-6.3-astra"
    api = service.listing(name, "api")
    subscription = service.listing(name, "subscription")
    assert isinstance(subscription, CodexModel)
    assert api.supports_operation("chat", ["chat-completions"])
    assert not api.supports_operation("chat", ["codex"])
    assert subscription.supports_operation("chat", ["codex"])
    assert not subscription.supports_operation("chat", ["chat-completions"])
    assert {path.method for path in api.media_paths(None)} == {
        "openai_hosted",
        "openai_responses_image",
    }
    assert [path.method for path in subscription.media_paths(None)] == ["codex"]
    assert definition(OPENROUTER_BASE).listing(name, "subscription") is None


def test_explicit_capability_denials_override_family_defaults():
    model = Astra("gpt-6.3-astra")
    caps = model.capabilities(
        {
            "capabilities": {
                "hosted_shell": False,
                "web_search": False,
                "image_generation": False,
            }
        },
        video_enabled=True,
    )
    assert caps.image is caps.video is None
    assert not model.request_capabilities(caps).responses_search
    assert model.request_capabilities(Capabilities()).responses_search


def test_search_model_preserves_explicit_denial_and_requires_search():
    model = definition(OPENAI_BASE).model("gpt-5-search-api")
    caps = model.request_capabilities(Capabilities(web_search=False))
    assert caps.search_only
    assert not caps.web_search
    assert model.request_capabilities(Capabilities()).web_search


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("gpt-5", True),
        ("gpt-5.1-mini", True),
        ("gpt-6.3-astra-2026-12-01", True),
        ("gpt-6.3-luna", True),
        ("gpt-4.1-mini", True),
        ("gpt-4o-mini", True),
        ("gpt-5-2026-02-28", True),
        ("gpt-5-2026-02-30", False),
        ("gpt-5-2026-99-99", False),
        ("gpt-5-2026-02-28-extra", False),
    ],
)
def test_search_fallback_requires_known_family_and_valid_dated_suffix(name, expected):
    caps = GPT(name).request_capabilities(Capabilities())
    assert caps.web_search is expected
