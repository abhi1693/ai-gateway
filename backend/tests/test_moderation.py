import json

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import OpenAI
from test_alias_execution import AUTH, make
from test_embedding_providers import configure
from test_openai_images import png
from test_routing import update_alias

PATH = "/v1/moderations"


@pytest.mark.parametrize(
    "service,model",
    [
        ("openai", "omni-moderation-latest"),
        ("mistral", "mistral-moderation-2603"),
        ("custom", "check"),
    ],
)
async def test_moderation(storage, service, model):
    base = await configure(storage, service)
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": n, "model": model} for n in ("a", "b")],
    )
    target = "a/" + model

    def send(req):
        if req.method == "GET":
            row = {"id": model}
            if service == "custom":
                row["supported_endpoints"] = [PATH]
            return httpx.Response(
                200,
                json={
                    "data": [
                        row,
                        {"id": "chat"},
                        {"id": "other", "type": "moderation", "active": False},
                    ]
                },
            )
        assert str(req.url) == base + "/moderations"
        data = json.loads(req.content)
        assert set(data) == {"input", "model"}
        assert data["model"] == model
        items = data["input"]
        if items == "broken":
            return httpx.Response(200, json={"results": []})
        if isinstance(items, list) and isinstance(items[0], dict):
            assert service == "openai"
            assert items[1]["image_url"]["url"].startswith("data:image/png;base64,")
            items = "picture"
        rows = []
        for text in items if isinstance(items, list) else [items]:
            flag = text == "example"
            row = {
                "categories": {"violence": flag},
                "category_scores": {"violence": 0.9 if flag else 0.1},
                "extra": "secret",
            }
            if service != "mistral":
                row.update(
                    flagged=flag, category_applied_input_types={"violence": ["text"]}
                )
            rows.append(row)
        return httpx.Response(
            200, json={"results": rows, "model": "private", "ignored": "secret"}
        )

    with TestClient(make(storage, send), headers=AUTH) as c:
        detail = c.get("/v1/models/" + target + "?purpose=moderation")
        assert detail.status_code == 200, detail.text
        assert detail.json()["supported_endpoints"] == [PATH]
        assert {
            x["id"] for x in c.get("/v1/models?purpose=moderation").json()["data"]
        } == {target, "test"}
        assert target not in {x["id"] for x in c.get("/v1/models").json()["data"]}
        response = c.post(PATH, json={"model": target, "input": "hello"})
        assert response.status_code == 200, response.text
        assert response.json()["results"][0]["flagged"] is False
        response = c.post(PATH, json={"model": "test", "input": ["hello", "example"]})
        assert response.status_code == 200, response.text
        assert response.json()["model"] == "test"
        assert [r["flagged"] for r in response.json()["results"]] == [False, True]
        assert "secret" not in response.text
        assert "private" not in response.text
        assert (
            c.post(PATH, json={"model": target, "input": "broken"}).status_code == 502
        )
        assert (
            c.post(PATH, json={"model": "a/chat", "input": "hello"}).status_code == 404
        )
        parts = [
            {"type": "text", "text": "caption"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64," + png()},
            },
        ]
        media = c.post(PATH, json={"model": target, "input": parts})
        assert media.status_code == (200 if service == "openai" else 400), media.text
        sdk = OpenAI(
            api_key=AUTH["Authorization"].split()[1],
            base_url="http://testserver/v1",
            http_client=c,
            max_retries=0,
        )
        assert sdk.moderations.create(model=target, input="example").results[0].flagged
        for bad in (
            [],
            ["ok", 2],
            " ",
            [{"type": "image_url", "image_url": {"url": "https://example.com/pic"}}],
        ):
            assert c.post(PATH, json={"model": target, "input": bad}).status_code == 400
