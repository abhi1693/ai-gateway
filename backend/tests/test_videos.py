import base64
from unittest.mock import AsyncMock

import httpx
import pytest
from inference.service import Router
from media import content_files, videos
from openai import AsyncOpenAI
from storage import database as db
from storage import job_store
from test_embedding_providers import configure
from test_routing import AUTH, update_alias

PATH = "/v1/videos"


def test_video_request_normalizes_duration_and_size():
    request = videos.prepare(
        {
            "model": "a/m",
            "prompt": "animate a ball",
            "duration": "4",
            "size": "1280x720",
        }
    )
    assert request["video"]["duration"] == 4
    assert request["video"]["aspect_ratio"] == "16:9"
    assert request["modalities"] == ["video"]


def test_video_request_preserves_explicit_aspect_ratio_without_duration():
    request = videos.prepare(
        {"model": "a/m", "prompt": "animate a ball", "aspect_ratio": "9:16"}
    )
    assert request["video"] == {"aspect_ratio": "9:16"}


@pytest.mark.parametrize(
    "fields",
    [
        {"prompt": "  "},
        {"seconds": 4, "duration": 4},
        {"seconds": "04"},
        {"seconds": False},
        {"size": "1280x0"},
        {"size": "1280x720", "aspect_ratio": "16:9"},
        {"unexpected": "value"},
    ],
)
def test_video_request_rejects_ambiguous_or_invalid_options(fields):
    request = {"model": "a/m", "prompt": "animate a ball", **fields}
    with pytest.raises(ValueError):
        videos.prepare(request)


@pytest.mark.parametrize(
    "service,model", [("openai", "gpt-6.3-astra"), ("openrouter", "vendor/clip")]
)
async def test_video(storage, monkeypatch, service, model):
    await configure(storage, service)
    async with db.AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, "local")
        providers = row.config["providers"]
        row.config = {
            **row.config,
            "providers": {
                **providers,
                "a": {**providers["a"], "video_generation": True},
            },
        }

    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": n, "model": model} for n in ("a", "b")],
    )

    def send(req):
        assert req.method == "GET"
        rows = []
        if service == "openai":
            rows = [{"id": model}]
        elif req.url.path.endswith("/videos/models"):
            rows = [
                {
                    "id": model,
                    "input_modalities": ["text"],
                    "output_modalities": ["video"],
                    "supported_aspect_ratios": ["16:9"],
                    "supported_durations": [4],
                }
            ]
        return httpx.Response(200, json={"data": rows})

    raw = b"mock output"
    clip = content_files.media_part("mp4", base64.b64encode(raw).decode())
    generate = AsyncMock(return_value=(clip, {}) if service == "openai" else clip)
    monkeypatch.setattr("media." + service + "_video.generate", generate)
    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        for target in ("a/" + model, "test"):
            detail = await c.get("/v1/models/" + target + "?purpose=video")
            assert PATH in detail.json().get("supported_endpoints", []), detail.text
        body = {
            "model": "a/" + model,
            "prompt": "animate a bouncing ball",
            "size": "1280x720",
            "seconds": "4",
        }
        oversized = await c.post(
            PATH, json={**body, "prompt": "x" * content_files.TEXT_LIMIT}
        )
        assert oversized.status_code == 413
        assert (await c.post(PATH, json={**body, "seconds": False})).status_code == 400
        assert (await c.post(PATH, json={**body, "duration": 4})).status_code == 400
        assert (
            await c.post(PATH, content=b"{}", headers={"Content-Type": "text/plain"})
        ).status_code == 415
        res = await c.post(
            PATH,
            files={k: (None, v) for k, v in body.items()},
            headers={"Idempotency-Key": "video-test"},
        )
        assert res.status_code == 202, res.text
        url = res.headers["location"]
        assert res.json()["aspect_ratio"] == "16:9"
        assert (
            await c.post(PATH, json=body, headers={"Idempotency-Key": "video-test"})
        ).headers["location"] == url
        assert (await c.get(PATH)).json()["data"] == [res.json()]
        assert (await c.get(url + "/content")).status_code == 409
        job = await job_store.claim(storage)
        outcome = await router.jobs.execute(job)
        status = (await c.get(url)).json()
        assert outcome == "succeeded", status
        assert status["status"] == "completed"
        generate.assert_awaited_once()
        result = await c.get(url + "/content")
        assert result.content == raw
        assert result.headers["content-type"] == "video/mp4"
        assert (await c.delete(url)).status_code == 200
        assert (await c.get(url + "/content")).status_code == 410
        sdk = AsyncOpenAI(
            api_key="air_test", base_url="http://test/v1", http_client=c, max_retries=0
        )
        with pytest.warns(DeprecationWarning):
            video = await sdk.videos.create(**{**body, "model": "test"})
        assert video.status == "queued"
        page = (await c.get(PATH + "?limit=1")).json()
        assert page["has_more"]
        assert page["last_id"] == video.id
        second = (await c.get(PATH + "?after=" + video.id)).json()
        assert [item["id"] for item in second["data"]] == [res.json()["id"]]
        assert (await c.delete(PATH + "/" + video.id)).json()["status"] == "cancelled"
        queued = await c.post(PATH, json=body)
        assert (await c.delete(queued.headers["location"])).json()[
            "status"
        ] == "cancelled"
        other = await c.post(
            "/v1/jobs",
            json={
                "model": body["model"],
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
        assert (
            await c.delete(PATH + "/video_" + other.json()["id"])
        ).status_code == 404
        assert (await c.get(other.headers["location"])).json()["status"] == "queued"
