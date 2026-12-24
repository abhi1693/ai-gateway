import base64
import json

import httpx
import pytest
from openai import OpenAI
from test_image_inputs import fixture_image
from test_openai_images import ASTRA, FLARE, PROMPT, TARGET, client, png
from test_openrouter_images import NAME, ROW
from test_openrouter_images import client as router_client

PATH = "/v1/images/generations"


@pytest.mark.parametrize("model", [FLARE, ASTRA])
def test_generate(model):
    image = png()

    def send(req):
        data = json.loads(req.content)
        assert data.get("input", data.get("prompt")) == PROMPT
        if model == ASTRA:
            assert req.url.path == "/v1/responses"
            result = {
                "status": "completed",
                "output": [
                    {
                        "type": "image_generation_call",
                        "status": "completed",
                        "result": image,
                    }
                ],
            }
        else:
            assert req.url.path == PATH
            assert data["quality"] == "high"
            assert data["size"] == "1536x864"
            result = {"data": [{"b64_json": image}]}
        return httpx.Response(
            200, json={**result, "usage": {"input_tokens": 4, "output_tokens": 5}}
        )

    with client(send) as c:
        target = TARGET + model
        detail = c.get("/v1/models/" + target + "?purpose=image").json()
        assert PATH in detail["supported_endpoints"]
        sdk = OpenAI(
            api_key=c.headers["authorization"].split()[1],
            base_url="http://testserver/v1",
            http_client=c,
            max_retries=0,
        )
        result = sdk.images.generate(
            model=target, prompt=PROMPT, size="1536x864", quality="high"
        )
        assert result.data[0].b64_json == image
        res = c.post(
            PATH,
            json={
                "model": target,
                "prompt": PROMPT,
                "n": 1,
                "output_format": "png",
                "size": "1536x864",
                "quality": "high",
                "response_format": "b64_json",
            },
        )
        assert res.status_code == 200, res.text[:200]
        body = res.json()
        assert body.pop("created") > 0
        assert body == {
            "output_format": "png",
            "data": [{"b64_json": image}],
            "usage": {"input_tokens": 4, "output_tokens": 5, "total_tokens": 9},
        }


def test_router_jpeg():
    image = fixture_image("red", fmt="JPEG").split(",")[1]
    row = {
        **ROW,
        "supported_parameters": {
            **ROW["supported_parameters"],
            "output_format": {"type": "enum", "values": ["jpeg"]},
        },
    }

    def send(req):
        assert req.url.path.endswith("/images")
        assert json.loads(req.content)["output_format"] == "jpeg"
        return httpx.Response(
            200, json={"data": [{"b64_json": image, "media_type": "image/jpeg"}]}
        )

    with router_client(send, row=row) as c:
        res = c.post(
            PATH,
            json={
                "model": TARGET + NAME,
                "prompt": PROMPT,
                "size": "auto",
                "quality": "auto",
            },
        )
        assert res.status_code == 200, res.text[:200]
        assert res.json()["data"][0]["b64_json"] == image
        assert res.json()["output_format"] == "jpeg"


def test_rejections():
    with client(lambda req: pytest.fail("unexpected generation")) as c:
        for invalid in (
            {"prompt": " "},
            {"stream": True},
            {"n": True},
            {"n": 2},
            {"response_format": "url"},
            {"messages": []},
            {"size": "bogus"},
            {"model": TARGET + "unknown"},
        ):
            res = c.post(
                PATH, json={"model": TARGET + FLARE, "prompt": PROMPT, **invalid}
            )
            assert res.status_code == 400, res.text[:200]


def test_remote_result_is_not_delivered():
    def send(req):
        return httpx.Response(
            200, json={"data": [{"url": "https://private.invalid/result"}]}
        )

    with client(send) as c:
        reply = c.post(PATH, json={"model": TARGET + FLARE, "prompt": PROMPT})
        assert reply.status_code == 502
        assert reply.json()["error"]["code"] == "image_output_missing"
        assert "private.invalid" not in reply.text


SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 12"><path d="M0 0 L2 2"/></svg>'
SUN = TARGET + "gpt-image-2.6-sunburst"


@pytest.mark.parametrize("fmt", ["jpeg", "webp", "gif", "svg"])
def test_native_format(fmt):
    encoded = (
        base64.b64encode(SVG).decode()
        if fmt == "svg"
        else fixture_image("blue", fmt.upper(), animated=fmt == "gif").split(",")[1]
    )

    def send(req):
        assert json.loads(req.content)["output_format"] == fmt
        return httpx.Response(200, json={"data": [{"b64_json": encoded}]})

    with client(send) as c:
        variants = c.options("/v1/chat/completions", params={"model": SUN}).json()[
            "variants"
        ]
        assert fmt in variants[0]["image_output_formats"]
        detail = c.get("/v1/models/" + SUN + "?purpose=image").json()
        assert fmt in detail["capabilities"][0]["image_output_formats"]
        res = c.post(PATH, json={"model": SUN, "prompt": PROMPT, "output_format": fmt})
        assert res.status_code == 200, res.text[:180]
        assert res.json()["output_format"] == fmt
        assert res.json()["data"] == [{"b64_json": encoded}]


@pytest.mark.parametrize(
    "bad",
    [
        b"<script>alert(1)</script>",
        b'<image href="https://example.org"/>',
        b'<path onload="alert(1)"/>',
        b'<path fill="url(//example.org)"/>',
    ],
)
def test_reject_active_svg(bad):
    encoded = base64.b64encode(SVG.replace(b"</svg>", bad + b"</svg>")).decode()
    with client(
        lambda _: httpx.Response(200, json={"data": [{"b64_json": encoded}]})
    ) as c:
        res = c.post(
            PATH, json={"model": SUN, "prompt": PROMPT, "output_format": "svg"}
        )
        assert res.status_code == 502
        assert encoded not in res.text


def test_format_capabilities_before_dispatch():
    def fail(req):
        pytest.fail("unexpected paid request")

    with client(fail) as c, router_client(fail) as r:
        for api, model, fmt in (
            (c, TARGET + FLARE, "gif"),
            (c, TARGET + ASTRA, "svg"),
            (r, TARGET + NAME, "webp"),
        ):
            res = api.post(
                PATH, json={"model": model, "prompt": PROMPT, "output_format": fmt}
            )
            assert res.status_code == 400, res.text[:180]
            assert res.json()["error"]["code"] == "unsupported_image_format"


def test_router_selects_advertised_format_and_checks_bytes():
    webp = fixture_image("blue", "WEBP").split(",")[1]

    def send(req):
        assert json.loads(req.content)["output_format"] == "webp"
        return httpx.Response(
            200, json={"data": [{"b64_json": webp, "media_type": "image/webp"}]}
        )

    params = {
        **ROW["supported_parameters"],
        "output_format": {"type": "enum", "values": ["png", "webp"]},
    }
    with router_client(send, row={**ROW, "supported_parameters": params}) as c:
        res = c.post(
            PATH,
            json={"model": TARGET + NAME, "prompt": PROMPT, "output_format": "webp"},
        )
        assert res.json()["data"] == [{"b64_json": webp}]
        assert res.json()["output_format"] == "webp"


@pytest.mark.parametrize("fmt", ["jpeg", "gif", "svg"])
def test_reject_mismatched_provider_bytes(fmt):
    with client(
        lambda _: httpx.Response(200, json={"data": [{"b64_json": png()}]})
    ) as c:
        res = c.post(PATH, json={"model": SUN, "prompt": PROMPT, "output_format": fmt})
        assert res.status_code == 502
        assert res.json()["error"]["code"] == "invalid_provider_file"
