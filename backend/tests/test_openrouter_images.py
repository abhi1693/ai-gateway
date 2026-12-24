"""Exercise native Images without ever fetching a remote user's media URL."""

import json

import httpx
import pytest
from config.settings import OPENROUTER_BASE, Settings
from fastapi.testclient import TestClient
from test_completions import AUTH, CHAT, gateway
from test_image_inputs import (
    INSTRUCTION,
    LOGO,
    SOURCE,
    STYLE,
    edit,
    fixture_image,
    picture,
)
from test_openai_images import TARGET, request

NAME = "vendor/photo"
ROW = {
    "id": NAME,
    "architecture": {
        "input_modalities": ["text", "image"],
        "output_modalities": ["image"],
    },
    "supported_parameters": {
        "input_references": {
            "type": "range",
            "min": 0,
            "max": 3,
            "min_edge": 10,
            "max_pixels": 10000000,
        },
        "aspect_ratio": {"type": "enum", "values": ["16:9", "1:1", "auto", "bad"]},
        "quality": {"type": "enum", "values": ["high", "low"]},
        "output_format": {"type": "enum", "values": ["png", "jpeg"]},
    },
}
PNG = fixture_image("red", size=(160, 90))


def client(send, *, row=ROW, chat=(), url=OPENROUTER_BASE):
    def dispatch(req):
        assert req.headers["authorization"] == "Bearer synthetic"
        if req.method == "GET":
            if str(req.url) == url + "/models/user":
                return httpx.Response(200, json={"data": list(chat)})
            assert url == OPENROUTER_BASE
            assert str(req.url) == OPENROUTER_BASE + "/images/models"
            if row is None:
                return httpx.Response(503)
            return httpx.Response(200, json={"data": [row]})
        return send(req)

    cfg = Settings(
        providers={"studio": {"base_url": url, "provider_id": "openrouter"}},
        projects={"test": {"providers": ["studio"]}},
    )
    return TestClient(
        gateway(
            cfg,
            {AUTH["Authorization"]: "test"},
            transport=httpx.MockTransport(dispatch),
            keys={"studio": "synthetic"},
        ),
        headers=AUTH,
    )


@pytest.mark.parametrize("action", ["edit", "generate", "prompt"])
def test_openrouter_native_mapping_and_delivery(action):
    parts = [picture(p) for p in (SOURCE, LOGO, STYLE)] if action != "prompt" else []

    def send(req):
        assert str(req.url) == OPENROUTER_BASE + "/images"
        data = json.loads(req.content)
        prompt = data.pop("prompt")
        if action == "prompt":
            assert prompt == INSTRUCTION
        else:
            assert prompt.endswith(INSTRUCTION)
            assert ("Image 1 is the source" in prompt) == (action == "edit")
            assert data.pop("input_references") == parts
        assert data == {
            "model": NAME,
            "quality": "low",
            "aspect_ratio": "16:9",
            "output_format": "png",
            "response_format": "b64_json",
        }
        return httpx.Response(
            200,
            json={
                "data": [{"b64_json": PNG.split(",")[1], "media_type": "image/png"}],
                "usage": {
                    "prompt_tokens": 123,
                    "completion_tokens": 321,
                    "total_tokens": 444,
                },
            },
        )

    with client(send) as c:
        assert [
            row["id"] for row in c.get("/v1/models?purpose=image").json()["data"]
        ] == [TARGET + NAME]
        (variant,) = c.options(CHAT, params={"model": TARGET + NAME}).json()["variants"]
        assert variant["image_backend"] == "openrouter_images"
        assert variant["image_editing"]
        assert variant["image_references"]
        assert not variant["image_mask"]
        assert variant["image_max_inputs"] == 3
        assert variant["image_min_edge"] == 10
        assert variant["image_aspect_ratios"] == ["16:9", "1:1"]
        data = edit(
            NAME,
            action=action if action != "prompt" else None,
            mask=None,
            parts=parts,
            settings={"aspect_ratio": "16:9", "quality": "low"},
        )
        assert c.post(CHAT + "/validate", json=data).json()["valid"]
        res = c.post(CHAT, json=data)
        assert res.status_code == 200, res.text[:300]
        assert res.json()["choices"][0]["message"]["images"] == [picture(PNG)]
        assert res.json()["usage"]["total_tokens"] == 444


@pytest.mark.parametrize(
    "body,code",
    [
        (edit(NAME, settings={}), "unsupported_image_mask"),
        (
            edit(NAME, mask=None, settings={"aspect_ratio": "1:2"}),
            "unsupported_image_options",
        ),
        (
            edit(
                NAME, mask=None, settings={"size": "1536x864", "aspect_ratio": "16:9"}
            ),
            "unsupported_image_options",
        ),
        (
            edit(NAME, mask=None, settings={}, parts=[picture(LOGO)] * 4),
            "image_model_input_limit",
        ),
        (
            edit(
                NAME,
                mask=None,
                settings={},
                parts=[picture(fixture_image("red", size=(5, 10)))],
            ),
            "image_model_dimensions",
        ),
        (request(NAME), "image_inputs_required"),
    ],
)
def test_reject_incompatible_or_oversized_before_dispatch(body, code):
    params = ROW["supported_parameters"]
    row = {
        **ROW,
        "supported_parameters": {
            **params,
            "input_references": {**params["input_references"], "min": 1},
        },
    }
    with client(lambda _: pytest.fail("unexpected paid request"), row=row) as c:
        if code == "image_inputs_required":
            detail = c.get("/v1/models/" + TARGET + NAME + "?purpose=image").json()
            path = "/v1/images/generations"
            assert path not in detail["supported_endpoints"]
            rejected = c.post(path, json={"model": TARGET + NAME, "prompt": "A flower"})
            assert rejected.json()["error"]["code"] == code
        preflight = c.post(CHAT + "/validate", json=body)
        error = preflight.json()["error"]
        # Syntax errors fail parsing, incompatibilities return a preflight report.
        assert (error if preflight.is_success else error["code"]) == code
        r = c.post(CHAT, json=body)
        assert r.status_code == 400
        assert r.json()["error"]["code"] == code


@pytest.mark.parametrize(
    "item,code",
    [
        ({"url": "https://invalid.example/ignored"}, "image_output_missing"),
        (
            {"b64_json": PNG.split(",")[1], "media_type": "image/jpeg"},
            "invalid_provider_file",
        ),
        ({"b64_json": SOURCE.split(",")[1]}, "image_ratio_mismatch"),
    ],
)
def test_native_rejects_links_invalid_type_or_aspect(item, code):
    with client(lambda _: httpx.Response(200, json={"data": [item]})) as c:
        r = c.post(CHAT, json=request(NAME, image={"aspect_ratio": "1:1"}))
        assert r.status_code == 502
        assert r.json()["error"]["code"] == code


def test_catalog_failure_no_expansion_on_custom_endpoints_and_chat_preserved():
    def send(req):
        assert req.url.path.endswith("/chat/completions")
        return httpx.Response(
            200,
            json={
                "model": NAME,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "OK"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    for url, row in (
        (OPENROUTER_BASE, None),
        (OPENROUTER_BASE, ROW),
        ("https://example.test/proxy", ROW),
    ):
        with client(send, chat=[{"id": NAME}], row=row, url=url) as c:
            req = request(NAME)
            del req["modalities"]
            assert c.post(CHAT, json=req).status_code == 200
            images = c.get("/v1/models?purpose=image").json()["data"]
            assert bool(images) == (url == OPENROUTER_BASE and row is not None)


def test_native_unadvertised_format_requires_checked_raster():
    params = ROW["supported_parameters"].copy()
    del params["output_format"]

    def send(req):
        assert "output_format" not in json.loads(req.content)
        return httpx.Response(200, json={"data": [{"b64_json": STYLE.split(",")[1]}]})

    with client(send, row={**ROW, "supported_parameters": params}) as c:
        assert c.post(CHAT, json=request(NAME)).json()["choices"][0]["message"][
            "images"
        ] == [picture(STYLE)]
