"""Offline provider contracts, bounded delivery and cleanup on failure."""

import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from media import openai_video as hosted
from media import openrouter_video as native
from media import video_delivery as delivery
from media.video_delivery import VideoError
from test_file_worker import mp4_box, video_track

CLIP = (
    mp4_box(b"ftyp", bytes(8))
    + mp4_box(b"moov", video_track())
    + mp4_box(b"mdat", bytes(8))
)
CONTAINER = "cntr_test"
FILES = f"{hosted.CONTAINERS}/{CONTAINER}/files"
FILE = {
    "id": "cfile_test",
    "container_id": CONTAINER,
    "source": "assistant",
    "path": hosted.OUTPUT,
    "bytes": len(CLIP),
}
HEADERS = {"Authorization": "Bearer test"}


def shell_response(status):
    result = {"outcome": {"type": "exit", "exit_code": 0}}
    output = {"type": "shell_call_output", "status": "completed", "output": [result]}
    body = {"status": status, "output": [output]}
    if status == "incomplete":
        body["incomplete_details"] = {"reason": "max_output_tokens"}
    return httpx.Response(200, json=body)


def clip_response():
    return httpx.Response(200, content=CLIP, headers={"Content-Type": "video/mp4"})


def assert_clip(part):
    url = part["video_url"]["url"]
    assert url == "data:video/mp4;base64," + base64.b64encode(CLIP).decode()


@pytest.mark.parametrize("status", ["completed", "incomplete"])
async def test_hosted_video_retrieves_only_bound_output_and_cleans_up(status):
    calls = []

    def respond(request):
        url = str(request.url)
        calls.append((request.method, url))
        assert request.headers["Authorization"] == HEADERS["Authorization"]
        assert "cookie" not in request.headers
        if url == hosted.CONTAINERS:
            body = json.loads(request.content)
            assert body["network_policy"] == {"type": "disabled"}
            return httpx.Response(
                200,
                json={**body, "id": CONTAINER},
                headers={"set-cookie": "ignored=1; Path=/"},
            )
        if url == hosted.OPENAI_BASE + "/responses":
            body = json.loads(request.content)
            assert body["tools"][0]["environment"]["container_id"] == CONTAINER
            assert body["max_output_tokens"] == 512
            return shell_response(status)
        if url == FILES + "?limit=100":
            return httpx.Response(
                200, json={"data": [{"path": "/mnt/data/other.txt"}, FILE]}
            )
        if url == FILES + "/cfile_test/content":
            return clip_response()
        assert request.method == "DELETE"
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        clip, usage = await hosted.generate(
            client,
            HEADERS,
            None,
            "model",
            "brief",
            {"duration": 2, "aspect_ratio": "16:9"},
            512,
        )
    assert_clip(clip)
    assert usage == {}
    assert calls == [
        ("POST", hosted.CONTAINERS),
        ("POST", hosted.OPENAI_BASE + "/responses"),
        ("GET", FILES + "?limit=100"),
        ("GET", FILES + "/cfile_test/content"),
        ("DELETE", hosted.CONTAINERS + "/" + CONTAINER),
    ]


@pytest.mark.parametrize(
    "settings",
    [
        {"network_policy": {"type": "enabled"}},
        {"network_policy": None},
        {"memory_limit": "4g"},
    ],
)
async def test_hosted_rejects_unsafe_container_before_inference(settings):
    calls = []

    def respond(request):
        calls.append(request.method)
        if request.method == "DELETE":
            return httpx.Response(404)
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "name": body["name"],
                "id": CONTAINER,
                **settings,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(VideoError) as exc:
            await hosted.generate(client, HEADERS, None, "model", "brief", {}, None)
    assert exc.value.code == "invalid_provider_response"
    assert calls == ["POST", "DELETE"]


@pytest.mark.parametrize(
    "listing,code",
    [
        ({"data": [FILE], "has_more": True}, "invalid_provider_response"),
        ({"data": [FILE, FILE]}, "hosted_video_missing"),
        ({"data": [{**FILE, "source": "user"}]}, "invalid_provider_file"),
        ({"data": [{**FILE, "container_id": "other"}]}, "invalid_provider_file"),
        ({"data": [{**FILE, "bytes": delivery.LIMIT + 1}]}, "video_too_large"),
    ],
)
async def test_invalid_file_listing_stops_before_download(listing, code):
    def respond(request):
        assert str(request.url) == FILES + "?limit=100"
        return httpx.Response(200, json=listing)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(VideoError) as exc:
            await hosted.download(client, HEADERS, None, CONTAINER, {})
    assert exc.value.code == code


@pytest.mark.parametrize(
    "response,code",
    [
        ({"status": "failed"}, "video_generation_failed"),
        ({"status": "completed", "output": [None]}, "invalid_provider_response"),
        (
            {"status": "completed", "output": [{"type": "message", "content": None}]},
            "invalid_provider_response",
        ),
        (
            {
                "status": "completed",
                "output": [{"type": "message", "content": [{"type": "refusal"}]}],
            },
            "hosted_video_refused",
        ),
        ({"status": "incomplete", "output": []}, "hosted_video_incomplete"),
        (
            {
                "status": "incomplete",
                "incomplete_details": {"reason": "max_output_tokens"},
                "output": [
                    {"type": "shell_call"},
                    {"type": "message", "content": [{"type": "refusal"}]},
                ],
            },
            "hosted_video_refused",
        ),
        (
            {
                "status": "incomplete",
                "output": [{"type": "shell_call"}],
                "incomplete_details": {"reason": "max_output_tokens"},
            },
            "hosted_video_token_limit",
        ),
    ],
)
def test_failed_or_refused_turns_do_not_release_output(response, code):
    with pytest.raises(VideoError) as exc:
        hosted.check_response(response)
    assert exc.value.code == code


@pytest.mark.parametrize(
    "headers,code",
    [
        ({"content-type": "text/plain"}, "invalid_provider_file"),
        ({"content-length": "1"}, "invalid_provider_file"),
        ({"content-length": "unknown"}, "invalid_provider_file"),
        ({"content-length": str(delivery.LIMIT + 1)}, "video_too_large"),
        ({"content-encoding": "custom"}, "unexpected_encoding"),
    ],
)
async def test_download_headers(headers, code):
    def respond(request):
        return httpx.Response(
            200, headers={"content-type": "video/mp4", **headers}, content=CLIP
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(VideoError) as exc:
            await delivery.fetch(client, HEADERS, None, FILES, download=True)
    assert exc.value.code == code


async def test_unannounced_download_limit(monkeypatch):
    monkeypatch.setattr(delivery, "LIMIT", 5)

    async def chunks():
        yield b"abc"
        yield b"def"

    def respond(request):
        return httpx.Response(
            200, headers={"content-type": "video/mp4"}, content=chunks()
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(VideoError) as exc:
            await delivery.fetch(client, HEADERS, None, FILES, download=True)
    assert exc.value.code == "video_too_large"


async def test_meter_recheck_and_dispatch():
    meter = SimpleNamespace(
        recheck=AsyncMock(side_effect=[None, "revoked"]),
        sent=False,
        dispatch=Mock(),
        observation=SimpleNamespace(),
    )

    def respond(request):
        assert request.method == "POST"
        return httpx.Response(429)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(VideoError) as exc:
            await delivery.fetch(client, HEADERS, meter, FILES, payload=b"{}")
        assert exc.value.provider_status == meter.observation.provider_status == 429
        with pytest.raises(VideoError) as exc:
            await delivery.fetch(client, HEADERS, meter, FILES)
    assert exc.value.code == "revoked"
    meter.dispatch.assert_called_once()


@pytest.mark.parametrize(
    "options,code",
    [({"duration": 5}, "video_format_mismatch"), ({}, "invalid_provider_file")],
)
async def test_worker_errors_are_projected(options, code):
    raw = CLIP if options else b"not a clip"
    encoded_clip = base64.b64encode(raw).decode()
    with pytest.raises(VideoError) as exc:
        await delivery.checked_clip(encoded_clip, hosted=True, options=options)
    assert exc.value.code == code


@pytest.mark.parametrize("foreign", [False, True])
async def test_native_job_only_downloads_from_poll_origin(monkeypatch, foreign):
    monkeypatch.setattr(native, "POLL_SECONDS", 0)
    poll = native.VIDEOS + "/job"
    url = "https://other.test/video" if foreign else poll + "/content?index=0"
    calls = []

    def respond(request):
        calls.append(str(request.url))
        if str(request.url) == native.VIDEOS:
            assert json.loads(request.content)["duration"] == 2
            return httpx.Response(
                202, json={"id": "job", "status": "pending", "polling_url": poll}
            )
        if str(request.url) == poll:
            return httpx.Response(
                200,
                json={
                    "id": "job",
                    "status": "completed",
                    "unsigned_urls": [url],
                    "duration": 2,
                },
            )
        assert str(request.url) == poll + "/content?index=0"
        return clip_response()

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        meter = SimpleNamespace(
            recheck=AsyncMock(return_value=None),
            observation=SimpleNamespace(),
            sent=False,
            dispatch=Mock(),
            pricing=Mock(),
        )
        operation = native.generate(
            client, HEADERS, meter, "model", "brief", {"duration": 2}
        )
        if foreign:
            with pytest.raises(VideoError) as exc:
                await operation
            assert exc.value.code == "video_output_missing"
            assert calls == [native.VIDEOS, poll]
        else:
            assert_clip(await operation)
            meter.pricing.count.assert_any_call("videos", 1)
            meter.pricing.count.assert_any_call("seconds", 2)
            meter.dispatch.assert_called_once()
            assert calls == [native.VIDEOS, poll, url]


@pytest.mark.parametrize(
    "response", [httpx.Response(200, text="ok"), httpx.Response(200, json=[])]
)
async def test_job_metadata_requires_json_object(response):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: response)
    ) as client:
        with pytest.raises(VideoError) as exc:
            await delivery.fetch(client, HEADERS, None, FILES)
    assert exc.value.code == "invalid_provider_response"


def test_native_catalog_requires_text_to_video_and_filters_controls():
    row = {
        "input_modalities": [{"type": "text"}],
        "output_modalities": ["video"],
        "supported_durations": [4, 2, 4, True, -1, "auto"],
        "supported_aspect_ratios": ["auto", "16:9", "16:9", None],
    }
    rows = [
        None,
        {},
        row,
        {**row, "required_input_modalities": ["image"]},
        {**row, "supported_tasks": ["edit"]},
    ]
    assert list(native.eligible(rows)) == [row]
    assert native.controls(row) == {
        "video_durations": (2, 4),
        "video_ratios": ("16:9",),
    }
    assert native.controls({"supported_durations": [2] * 129}) == {
        "video_durations": (),
        "video_ratios": (),
    }


@pytest.mark.parametrize(
    "job,code",
    [
        ({"id": None}, "invalid_provider_response"),
        (
            {"id": "one", "polling_url": native.VIDEOS + "/two"},
            "invalid_provider_response",
        ),
        (
            {"id": "one", "polling_url": native.VIDEOS + "/one", "status": "failed"},
            "video_generation_failed",
        ),
    ],
)
async def test_invalid_native_job_stops_after_submission(job, code):
    calls = []

    def respond(request):
        calls.append(request.method)
        return httpx.Response(200, json=job)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(VideoError) as exc:
            await native.generate(client, HEADERS, None, "model", "brief")
    assert exc.value.code == code
    assert calls == ["POST"]


async def test_hosted_grant_revoked_after_download_still_releases_container(
    monkeypatch,
):
    meter = SimpleNamespace(recheck=AsyncMock(return_value="revoked"), pricing=Mock())

    async def fetch(client, headers, meter, url, *, payload, **kwargs):
        if url == hosted.CONTAINERS:
            return {"name": json.loads(payload)["name"], "id": CONTAINER}
        return {"status": "completed", "output": []}

    monkeypatch.setattr(hosted, "fetch", fetch)
    monkeypatch.setattr(hosted, "download", AsyncMock(return_value={}))
    cleanup = AsyncMock()
    monkeypatch.setattr(hosted, "remove", cleanup)
    async with httpx.AsyncClient() as client:
        with pytest.raises(VideoError) as exc:
            await hosted.generate(client, HEADERS, meter, "model", "brief", {}, None)
    assert exc.value.code == "revoked"
    meter.pricing.count.assert_called_once_with("containers", 1)
    cleanup.assert_awaited_once_with(
        client, HEADERS, hosted.CONTAINERS + "/" + CONTAINER
    )


@pytest.mark.parametrize(
    "headers,code",
    [
        ({}, "provider_credentials_unavailable"),
        (HEADERS, "invalid_provider_response"),
    ],
)
async def test_no_cleanup_for_unverified_container(headers, code):
    calls = []

    def respond(request):
        calls.append(request.method)
        return httpx.Response(200, json={"id": CONTAINER, "name": "unrelated"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(VideoError) as exc:
            await hosted.generate(client, headers, None, "model", "brief", {}, None)
    assert exc.value.code == code
    assert calls == (["POST"] if headers else [])


@pytest.mark.parametrize(
    "status,code",
    [
        ("completed", "hosted_video_missing"),
        ("incomplete", "hosted_video_token_limit"),
    ],
)
async def test_missing_clip_preserves_original_failure_even_if_cleanup_fails(
    status, code
):
    calls = []

    def respond(request):
        calls.append(request.method)
        if request.method == "DELETE":
            raise httpx.ConnectError("cleanup unavailable")
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        if str(request.url) == hosted.CONTAINERS:
            return httpx.Response(
                200, json={"id": CONTAINER, "name": json.loads(request.content)["name"]}
            )
        return shell_response(status)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(VideoError) as exc:
            await hosted.generate(client, HEADERS, None, "model", "brief", {}, 512)
    assert exc.value.code == code
    assert calls == ["POST", "POST", "GET", "DELETE"]


async def test_disconnect_during_container_creation_waits_for_cleanup_without_starting_generation():
    import asyncio

    started = asyncio.Event()
    release = asyncio.Event()
    requests = []

    async def respond(request):
        requests.append((request.method, str(request.url)))
        if request.method == "DELETE":
            return httpx.Response(204)
        started.set()
        await release.wait()
        return httpx.Response(
            200, json={"id": CONTAINER, "name": json.loads(request.content)["name"]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        async with asyncio.timeout(3):
            task = asyncio.create_task(
                hosted.generate(client, HEADERS, None, "model", "brief", {}, 512)
            )
            await started.wait()
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
    assert requests == [
        ("POST", hosted.CONTAINERS),
        ("DELETE", f"{hosted.CONTAINERS}/{CONTAINER}"),
    ]
