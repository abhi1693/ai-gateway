"""Provider adapters share defaults without leaking provider-specific behavior."""

import httpx
import pytest
from providers import BUILTINS, Definition, catalog, definition
from providers.vllm import VLLM
from settings import OPENAI_BASE, Provider


def test_builtin_registry_resolves_each_adapter_by_id_and_url():
    assert len({type(item) for item in BUILTINS}) == len(BUILTINS)
    for item in BUILTINS:
        assert isinstance(item, Definition)
        assert definition(item.url + "/") is item
        assert definition("https://custom.example/v1", item.id) is item
        assert not item.supports_chat({"id": "m", "type": "embedding"})


@pytest.mark.parametrize(
    ("provider_id", "metadata"),
    [
        ("groq", {"active": False}),
        ("mistral", {"capabilities": {"completion_chat": False}}),
        ("openrouter", {"output_modalities": ["image"]}),
        ("fireworks", {"supportsChat": False}),
        ("together", {"type": "image"}),
    ],
)
def test_chat_filters_are_provider_specific(provider_id, metadata):
    url = "https://custom.example/v1"
    row = {"id": "m", **metadata}
    assert not definition(url, provider_id).supports_chat(row)
    assert definition(url).supports_chat(row)


@pytest.mark.parametrize("provider_id", ["fireworks", "together"])
def test_list_catalogs_accept_wrapped_and_unwrapped_rows(provider_id):
    adapter = definition("https://custom.example/v1", provider_id)
    rows = [{"id": "m"}, {"id": "vector", "type": "embedding"}]
    for payload in (rows, {"data": rows}):
        assert adapter.parse_page(payload, None, None, None) == {"data": [{"id": "m"}]}


def test_local_url_override_preserves_adapter_and_default(monkeypatch):
    url = "https://inference.internal/v1"
    monkeypatch.setenv(
        "LOCAL_PROVIDER_URLS", '{"vllm":"https://inference.internal/v1/"}'
    )
    entries, _ = catalog(["vllm"])
    assert isinstance(entries["vllm"], VLLM)
    assert entries["vllm"].url == url
    assert definition(url, "vllm").url == "http://vllm:8000/v1"


def test_custom_openai_endpoint_does_not_enable_hosted_media():
    adapter = definition(OPENAI_BASE)
    custom = Provider(provider_id="openai", base_url="https://custom.example/v1")
    official = Provider(base_url=OPENAI_BASE)
    row = {"id": "gpt-image-2"}
    assert adapter.capabilities(row, provider=official).image_only
    assert not adapter.capabilities(row, provider=custom).image_only


def test_explicit_custom_id_takes_precedence_over_builtin_url():
    adapter = definition(OPENAI_BASE, "custom-endpoint")
    assert type(adapter) is Definition
    assert adapter.id == "custom-endpoint"
    assert adapter.url == OPENAI_BASE
    assert adapter.oauth is None


def test_xai_api_key_uses_standard_chat_page():
    adapter = definition("https://api.x.ai/v1")
    provider = Provider(base_url=adapter.url)
    rows = [{"id": "m", "type": "embedding"}, {"id": "chat"}]
    assert adapter.parse_page({"data": rows}, provider, None, None) == {
        "data": [{"id": "chat"}]
    }


async def test_inherited_listing_uses_configured_url_and_filters_each_page():
    url = "https://custom.example/v1"
    provider = Provider(base_url=url, provider_id="groq")
    adapter = definition(url, provider.provider_id)
    calls = []

    def handle(request):
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={
                    "data": [{"id": "first"}, {"id": "inactive", "active": False}],
                    "has_more": True,
                },
            )
        return httpx.Response(
            200, json={"data": [{"id": "last", "context_window": 8192}]}
        )

    caps, facts = {}, {}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        models = await adapter.list_models(
            client, provider, capabilities=caps, facts=facts
        )
    assert calls == [url + "/models", url + "/models?after=inactive"]
    assert set(models) == set(caps) == set(facts) == {"first", "last"}
    assert facts["last"]["context"] == 8192


async def test_repeated_cursor_does_not_publish_partial_capabilities():
    provider = Provider(base_url="https://custom.example/v1")
    adapter = definition(provider.base_url)
    page = {"data": [{"id": "first"}], "has_more": True}
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=page))
    caps = {"previous": adapter.capabilities({})}
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(ValueError):
            await adapter.list_models(client, provider, capabilities=caps)
    assert set(caps) == {"previous"}


def test_custom_catalog_choice_uses_local_fallback_without_brand_metadata():
    _, choices = catalog(["https://custom.example/v1"])
    custom = next(item for item in choices if item.id.startswith("custom-"))
    assert custom.icon == "server"
    assert custom.profile is None
    assert custom.oauth_description is None
    assert custom.methods == ["api_key", "keyless"]


async def test_anthropic_workspace_key_and_native_model_pages():
    from catalog import connection, http_models

    entries, choices = catalog(["anthropic"])
    adapter = entries["anthropic"]
    choice = next(item for item in choices if item.id == adapter.id)
    assert choice.methods == ["api_key"]
    provider = Provider(provider_id=adapter.id, base_url=adapter.url)
    pages = []

    def dispatch(request):
        assert request.headers["authorization"] == "Bearer synthetic"
        assert request.headers["anthropic-version"] == "2026-10-21"
        assert request.url.path == "/v1/models"
        pages.append(dict(request.url.params))
        if len(pages) == 1:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "claude-test",
                            "type": "model",
                            "max_input_tokens": 200000,
                            "max_tokens": 8192,
                            "capabilities": {
                                "image_input": {"supported": True},
                                "structured_outputs": {"supported": True},
                            },
                        },
                        {"id": "old", "lifecycle": "retired"},
                    ],
                    "has_more": True,
                    "last_id": "old",
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "text-only",
                        "capabilities": {"image_input": {"supported": False}},
                    }
                ]
            },
        )

    capabilities, facts = {}, {}
    models = await http_models(
        provider,
        httpx.MockTransport(dispatch),
        connection(provider, "synthetic"),
        capabilities,
        facts,
    )
    assert pages == [{}, {"after_id": "old"}]
    assert set(models) == {"claude-test", "text-only"}
    assert capabilities["text-only"].inputs == ("text",)
    assert capabilities["claude-test"].inputs == ("text", "image")
    assert capabilities["claude-test"].efforts == ()
    assert facts["claude-test"]["context"] == 200000
    assert facts["claude-test"]["output"] == 8192
