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
            assert data["quality"] == "high" and data["size"] == "1536x864"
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
        assert res.json()["data"][0]["b64_json"].startswith("iVBOR")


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
