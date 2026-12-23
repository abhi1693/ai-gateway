"""Provider leases must follow the lifetime of the answer they protect."""

import asyncio
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from completion_pipeline.attempts import CompletionPipeline
from fastapi.responses import JSONResponse


@pytest.mark.parametrize("mode", ["delivery", "review", "cancel"])
async def test_attempt_cleanup_order(mode):
    events = []
    response = JSONResponse({"answer": "ok"})

    async def dispatch(data, connection, stack):
        stack.callback(events.append, "release")
        if mode == "cancel":
            raise asyncio.CancelledError
        return response

    async def review(*args):
        events.append("review")
        return True

    pipeline = CompletionPipeline(Mock(), AsyncMock(), AsyncMock(), Mock())
    run = Mock(
        native=False,
        buffered=mode == "review",
        report={"attempts": [{}]},
        budget_error=Mock(return_value=None),
        validate_answer=AsyncMock(return_value=None),
    )
    request = SimpleNamespace(scope={"review": review})
    async with AsyncExitStack() as stack:
        attempt = pipeline.run_attempt(
            request,
            dispatch,
            {},
            run,
            stack,
            SimpleNamespace(connection="provider"),
            {},
            recovering=False,
        )
        if mode == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await attempt
            assert events == ["release"]
        else:
            assert await attempt is response
            assert events == (["release", "review"] if mode == "review" else [])
    assert events.count("release") == 1
