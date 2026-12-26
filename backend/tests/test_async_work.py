"""The process and interpreter workers must preserve the JSON wire contract."""

import asyncio
import json

import pytest
from concurrency import async_work as work
from fastapi.responses import Response
from protocols.router_json import unique_object


async def test_isolated_json_round_trip_preserves_headers_utf8_and_unparsed_inputs():
    message = "文字" * (work.ISOLATE // 4)
    data = {"result": [message, True, None]}
    encoded = await work.encode(data, len(message.encode()), allow_nan=False)
    assert await work.decode(encoded, object_pairs_hook=unique_object) == data
    response = await work.json_response(
        data, size=len(encoded), status_code=201, headers={"X-Value": "fixture"}
    )
    assert response.status_code == 201
    assert response.headers["x-value"] == "fixture"
    assert message.encode() in response.body
    assert json.loads(response.body) == data
    assert await work.unpack(response) == data
    assert await work.unpack(Response(response.body)) == data


async def test_invalid_large_documents_cannot_bypass_depth_duplicate_or_number_checks():
    padding = b" " * work.ISOLATE
    with pytest.raises(ValueError):
        await work.decode(padding + b'{"k":1,"k":2}', object_pairs_hook=unique_object)
    with pytest.raises(ValueError, match="nesting limit exceeded"):
        await work.decode(padding + b"[" * 129 + b"]" * 129)
    with pytest.raises(ValueError):
        await work.encode([float("inf")], work.ISOLATE, allow_nan=False)
    assert await work.decode(padding + b"[]") == []


async def test_repeated_cancellation_waits_for_the_owned_operation_to_finish():
    started = asyncio.Event()
    release = asyncio.Event()
    committed = []

    async def write():
        started.set()
        await release.wait()
        committed.append("done")

    wrapped = asyncio.create_task(work.complete(write()))
    await started.wait()
    for _ in range(2):
        wrapped.cancel()
        await asyncio.sleep(0)
        assert not wrapped.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await wrapped
    assert committed == ["done"]


async def test_documents_at_the_thread_boundary_enforce_the_same_depth_limit():
    prefix = b" " * work.LARGE
    assert await work.decode(prefix + b'[{"model":"chat"}]') == [{"model": "chat"}]
    with pytest.raises(ValueError, match="nesting limit exceeded"):
        await work.decode(prefix + b"[" * 129 + b"]" * 129)
