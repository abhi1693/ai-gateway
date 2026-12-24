"""Provider contracts use synthetic catalogs and in-memory PNG files."""

import base64
import io
import json

import httpx
import pytest
from config.settings import OPENAI_BASE, Settings
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from inference.service import Router
from PIL import Image
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from storage import job_store
from test_completions import AUTH, CHAT, gateway

ASTRA = "gpt-6.3-astra"
FLARE = "gpt-image-2.5-flare"
MODELS = ("gpt-image-2", FLARE, "gpt-image-2.6-sunburst", ASTRA, "unknown")
PROMPT = "Make a landscape of a meadow"
TARGET = "studio/"
IMAGE = {"modalities": ["text", "image"]}


def request(model, **options):
    return {
        "model": TARGET + model,
        "messages": [{"role": "user", "content": PROMPT}],
        **IMAGE,
        **options,
    }


def png():
    buffer = io.BytesIO()
    Image.new("RGB", (1536, 864)).save(buffer, "PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def client(send, *, endpoint=OPENAI_BASE):
    def dispatch(req):
        assert req.headers["authorization"] == "Bearer fixture-key"
        if req.method == "GET":
            assert req.url.path == "/v1/models"
            return httpx.Response(200, json={"data": [{"id": m} for m in MODELS]})
        return send(req)

    cfg = Settings(
        providers={"studio": {"base_url": endpoint, "provider_id": "openai"}},
        features={"studio": {"defaults": {"web_search": True}}},
        projects={"test": {"providers": ["studio"]}},
    )
    app = gateway(
        cfg,
        {AUTH["Authorization"]: "test"},
        transport=httpx.MockTransport(dispatch),
        keys={"studio": "fixture-key"},
    )
    return TestClient(app, headers=AUTH)


@pytest.mark.parametrize("model", MODELS[:-1])
def test_native_image_delivery(model):
    encoded = png()
    settings = {"size": "1536x864", "quality": "high"}
    calls = []

    def send(req):
        calls.append(req.url.path)
        body = json.loads(req.content)
        assert req.method == "POST"
        assert req.url.host == "api.openai.com"
        assert body["model"] == model
        if model == ASTRA:
            assert req.url.path == "/v1/responses"
            assert body["store"] is False
            assert body["max_tool_calls"] == 1
            assert body["input"] == PROMPT
            assert body["tool_choice"] == {"type": "image_generation"}
            assert body["tools"] == [
                {
                    "type": "image_generation",
                    "action": "generate",
                    "output_format": "png",
                    **settings,
                }
            ]
            result = {
                "status": "completed",
                "output": [
                    {
                        "type": "image_generation_call",
                        "result": encoded,
                        "status": "completed",
                        "revised_prompt": "private metadata",
                    }
                ],
            }
        else:
            assert req.url.path == "/v1/images/generations"
            assert body == {
                "model": model,
                "prompt": PROMPT,
                "output_format": "png",
                "n": 1,
                **settings,
            }
            result = {"data": [{"b64_json": encoded, "url": "https://private.invalid"}]}
        return httpx.Response(
            200, json={**result, "usage": {"input_tokens": 11, "output_tokens": 43}}
        )

    with client(send) as c:
        payload = request(model, image=settings)
        assert c.post(CHAT + "/validate", json=payload).json()["valid"]
        assert not calls
        response = c.post(CHAT, json=payload)
        assert response.status_code == 200, response.text[:250]
        result = response.json()
        assert result["usage"] == {
            "prompt_tokens": 11,
            "completion_tokens": 43,
            "total_tokens": 54,
        }
        assert result["input_messages"] == payload["messages"]
        assert result["model"] == model
        items = result["choices"][0]["message"]["images"]
        assert items == [
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64," + encoded},
            }
        ]
        assert "private" not in response.text
        assert len(calls) == 1


def test_discovery_and_preflight_never_guess_image_support():
    def no_calls(req):
        pytest.fail("unexpected provider call")

    with client(no_calls) as c:
        listed = c.get("/v1/models?purpose=image").json()["data"]
        assert {row["id"] for row in listed} == {TARGET + m for m in MODELS[:-1]}
        variants = c.options(CHAT, params={"model": TARGET + ASTRA}).json()["variants"]
        assert {v["image_backend"] for v in variants} == {
            None,
            "openai_responses_image",
        }
        for body, reason in [
            (request("unknown"), "unsupported_image_output"),
            (request(FLARE, modalities=["text"]), "image_request_required"),
            (
                request("gpt-image-2", image={"quality": "max"}),
                "unsupported_image_options",
            ),
            (request(FLARE, image={"size": "200x200"}), "unsupported_image_options"),
            (request(FLARE, max_tokens=500), "unsupported_image_request"),
            (request(ASTRA, web_search_options={}), "unsupported_image_request"),
            (
                request(ASTRA, messages=request(ASTRA)["messages"] * 2),
                "unsupported_image_request",
            ),
        ]:
            assert c.post(CHAT + "/validate", json=body).json()["error"] == reason
            assert c.post(CHAT, json=body).json()["error"]["code"] == reason
        for body in (
            request(ASTRA, image={"model": "unsafe"}),
            request(ASTRA, tools=[]),
        ):
            assert c.post(CHAT, json=body).status_code == 400
    with client(no_calls, endpoint="https://different.example/v1") as c:
        assert c.get("/v1/models?purpose=image").json()["data"] == []
        assert c.post(CHAT, json=request(FLARE)).status_code == 400


@pytest.mark.parametrize(
    "item",
    [
        {"url": "https://private.invalid"},
        {"b64_json": "not base64"},
        {"b64_json": base64.b64encode(b"not an image").decode()},
        {"b64_json": png()},
    ],
)
def test_reject_missing_unsafe_or_wrong_sized_image(item):
    with client(lambda _: httpx.Response(200, json={"data": [item]})) as c:
        result = c.post(CHAT, json=request(FLARE, image={"size": "1024x1024"}))
        assert result.status_code == 502
        assert "private" not in result.text


@pytest.mark.parametrize(
    "status,detail,expected",
    [
        (
            400,
            {"code": "invalid_value", "param": "modalities[1]", "message": "private"},
            {"code": "invalid_value", "param": "modalities[1]"},
        ),
        (
            503,
            {"message": "No available capacity was found for the model"},
            {"reason": "capacity"},
        ),
        (400, {"message": "private", "param": "private", "code": "private"}, {}),
    ],
)
def test_error_context_is_allowlisted(status, detail, expected):
    rid = "req_" + "a" * 32
    with client(
        lambda _: httpx.Response(
            status, json={"error": detail}, headers={"x-request-id": rid}
        )
    ) as c:
        r = c.post(CHAT, json=request(FLARE))
        assert r.status_code == (502 if status == 503 else status)
        assert r.json()["error"]["provider_error"] == {"request_id": rid, **expected}
        assert "private" not in r.text
    with client(
        lambda _: httpx.Response(
            400, json={"error": {}}, headers={"x-request-id": "private"}
        )
    ) as c:
        r = c.post(CHAT, json=request(FLARE))
        assert "provider_error" not in r.json()["error"]
        assert "private" not in r.text


async def test_alias_only_image_job_and_safe_failure(storage):
    """A restricted token can discover its image alias and diagnose a paid call."""
    key = "air_image"
    async with AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, "local")
        row.identity = "owner"
        row.registered_at = 1
        row.config = Settings(
            providers={"studio": {"base_url": OPENAI_BASE, "provider_id": "openai"}},
            projects={"app": {"providers": ["studio"]}},
            aliases={
                name: {
                    "targets": [{"connection": "studio", "model": ASTRA}],
                    **options,
                }
                for name, options in (
                    ("art", {}),
                    ("private", {}),
                    ("reports", {"structured_output": "require"}),
                )
            },
        ).model_dump()
        row.credentials = {"studio": db.seal("local", "studio", OPENAI_BASE, "fake")}
        session.add(
            db.ApiToken(
                id="test",
                owner="local",
                issued_to="owner",
                project="app",
                digest=db.digest(key),
                label="test",
                policy=Policy(aliases=["art", "reports"]).model_dump(),
            )
        )

    calls = []
    upstream_id = "req_" + "1" * 32

    def send(req):
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": ASTRA}]})
        calls.append(req.url.path)
        body = json.loads(req.content)
        if body["input"] == "A flower" or body["tools"][0]["action"] == "edit":
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "output": [
                        {
                            "type": "image_generation_call",
                            "status": "completed",
                            "result": png(),
                        }
                    ],
                    "usage": {"input_tokens": 4, "output_tokens": 7},
                },
            )
        return httpx.Response(
            503,
            headers={"x-request-id": upstream_id},
            json={"error": {"message": "No available capacity for private prompt"}},
        )

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router),
        base_url="http://test",
        headers={"Authorization": "Bearer " + key},
    ) as c:
        options = (await c.options("/v1/models")).json()
        assert "image" in options["query"]["purpose"]
        assert "decision" not in options["query"]["purpose"]
        targets = (await c.get("/v1/models?purpose=image")).json()["data"]
        assert [m["id"] for m in targets] == ["art"]
        payload = {**request(ASTRA, modalities=["image"]), "model": "art"}
        assert (await c.post(CHAT + "/validate", json=payload)).json()["valid"]
        assert (await c.post(CHAT, json=request(ASTRA))).status_code == 403
        job = await c.post("/v1/jobs", json=payload)
        assert job.status_code == 202
        assert not calls
        assert await router.jobs.execute(await job_store.claim(storage)) == "failed"
        result = await c.get("/v1/jobs/" + job.json()["id"])
        assert "private" not in result.text
        assert result.json()["error"] == {
            "code": "provider_unavailable",
            "status": 502,
            "provider_status": 503,
            "provider_error": {"request_id": upstream_id, "reason": "capacity"},
        }
        assert calls == ["/v1/responses"]
        path = "/v1/images/generations"
        detail = await c.get("/v1/models/art?purpose=image")
        assert path in detail.json()["supported_endpoints"]
        denied = await c.post(
            path, json={"model": TARGET + ASTRA, "prompt": "A flower"}
        )
        assert denied.status_code == 403
        generated = await c.post(
            path,
            json={"model": "art", "prompt": "A flower"},
            headers={"X-AI-Trace": "true"},
        )
        assert generated.status_code == 200, generated.text[:200]
        assert generated.headers["X-AI-Trace-ID"]
        assert generated.json()["data"] == [{"b64_json": png()}]
        assert generated.json()["usage"]["total_tokens"] == 11
        assert calls == ["/v1/responses"] * 2
        path = "/v1/images/edits"
        assert path in detail.json()["supported_endpoints"]
        edit = {
            "model": "art",
            "prompt": "Change the color",
            "images": [{"image_url": "data:image/png;base64," + png()}],
        }
        denied = await c.post(path, json={**edit, "model": TARGET + ASTRA})
        assert denied.status_code == 403
        edited = await c.post(
            path,
            data={"model": "art", "prompt": edit["prompt"]},
            files={"image": ("a.png", base64.b64decode(png()), "image/png")},
        )
        assert edited.status_code == 200, edited.text[:200]
        assert edited.headers["X-AI-Trace-ID"]
        assert edited.json()["data"] == [{"b64_json": png()}]
        assert calls == ["/v1/responses"] * 3
        variations = "/v1/images/variations"
        assert variations in detail.json()["supported_endpoints"]
        varied = await c.post(
            variations, json={"model": "art", "images": edit["images"]}
        )
        assert varied.status_code == 200, varied.text[:200]
        assert varied.json()["data"] == [{"b64_json": png()}]
        assert calls == ["/v1/responses"] * 4
