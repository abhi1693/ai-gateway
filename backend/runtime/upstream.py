"""Send a single admitted provider call and normalize delivery and observations."""

import asyncio
import json
import re
from contextlib import AsyncExitStack, aclosing
from dataclasses import dataclass

import codex_chat
import grok_responses
import httpx
from catalog import bounded
from chat_output import (
    Stream,
    capture_usage,
    error_usage,
    events,
    metadata,
    public_result,
)
from chat_protocol import decision_result, failure
from connection_usage import header_quota
from contracts import unique_object
from execution import Execution
from fastapi.responses import JSONResponse
from pool import ModelMissing
from token_policy import Meter


@dataclass(slots=True)
class ProviderCall:
    model: str
    meter: Meter | None
    run: Execution | None
    stack: AsyncExitStack

    async def result(self, body):
        if self.meter:
            observation = self.meter.observation
            choices = body.get("choices") or []
            message = (choices[0].get("message") or {}) if choices else {}
            observation.reported_model = body.get("model")
            observation.completed(message.get("content"))
            # Unbuffered inline traces are attached before the stack closes.
            # Other responses measure during settlement or local validation.
            if (
                self.run
                and self.run.trace
                and not self.run.buffered
                and observation.structured
            ):
                await asyncio.to_thread(observation.check_output)
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    async def codex(self, data, pool, pin, thread, turn):
        model, meter, stack = self.model, self.meter, self.stack
        usage = meter.stats if meter else {}
        meta = metadata(model)
        searches = meter.searches if meter else set()
        source = codex_chat.generate(pool, pin, thread, turn, usage, searches, meter)
        await stack.enter_async_context(aclosing(source))
        try:
            first = await anext(source)
            if meter:
                meter.observation.token()
            if data.get("stream"):
                include = data.get("stream_options") == {"include_usage": True}
                return Stream(
                    codex_chat.stream(
                        first, source, meta, usage, include, searches, meter
                    ),
                    stack,
                )
            text = first + "".join([part async for part in source])
            result = {
                **meta,
                "object": "chat.completion",
                "web_search_calls": len(searches),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": text},
                        "finish_reason": "stop",
                    }
                ],
            }
            if usage:
                result["usage"] = usage
            return await self.result(result)
        except ModelMissing:
            return failure(503, "codex_model_not_listed")
        except codex_chat.Unavailable:
            return failure(503, "codex_unavailable")
        except TimeoutError:
            if meter:
                meter.observation.status = 504
            return failure(504, "provider_timeout")
        except codex_chat.Rejection as exc:
            if meter:
                meter.observation.status = exc.status
            return failure(
                exc.status,
                exc.code,
                meter.retry_after if meter and exc.status == 429 else None,
            )
        except (StopAsyncIteration, *codex_chat.ERRORS):
            return failure(502, "codex_turn_failed")

    async def http(
        self,
        data,
        *,
        url,
        headers,
        transport,
        tls,
        decision,
        responses,
        include_usage,
        hide_usage,
    ):
        meter, stack = self.meter, self.stack
        try:
            client = await stack.enter_async_context(
                httpx.AsyncClient(
                    transport=transport,
                    verify=tls,
                    trust_env=False,
                    follow_redirects=False,
                    timeout=httpx.Timeout(90, connect=5),
                )
            )
            async with asyncio.timeout(120):
                if meter:
                    meter.dispatch()
                upstream = await stack.enter_async_context(
                    client.stream(
                        "POST",
                        url,
                        json=data,
                        headers=headers,
                    )
                )
                return await self.receive(
                    upstream, data, decision, responses, include_usage, hide_usage
                )
        except (httpx.TimeoutException, TimeoutError):
            if meter:
                meter.observation.status = 504
            return failure(504, "provider_timeout")
        except (httpx.HTTPError, ValueError, RecursionError, OverflowError, TypeError):
            if meter:
                meter.observation.status = 502
            return failure(502, "invalid_provider_response")

    async def receive(
        self, upstream, data, decision, responses, include_usage, hide_usage
    ):
        model, meter, stack = self.model, self.meter, self.stack
        if meter:
            meter.observation.status = upstream.status_code
        if meter and upstream.status_code in (200, 429):
            meter.report = header_quota(upstream.headers, model)
        if upstream.status_code != 200:
            await error_usage(upstream, meter)
            if upstream.status_code in (400, 422, 429):
                delay = upstream.headers.get("retry-after", "")
                if meter:
                    meter.sent = bool(meter.stats)
                return failure(
                    upstream.status_code,
                    "provider_rejected_request",
                    int(delay)
                    if upstream.status_code == 429 and re.fullmatch("[0-9]{1,8}", delay)
                    else None,
                )
            return failure(502, "provider_unavailable")
        if meter:
            meter.sent = True
        if upstream.headers.get("content-encoding", "identity") != "identity":
            return failure(502, "unexpected_encoding")
        mime = upstream.headers.get("content-type", "").split(";")[0].strip().lower()
        if responses and mime == "text/event-stream":
            if data.get("stream"):
                return Stream(
                    grok_responses.stream(upstream, model, meter, include_usage),
                    stack,
                )
            result = await grok_responses.collect(upstream, model, meter)
            return await self.result(result)
        if data.get("stream"):
            if mime != "text/event-stream":
                return failure(502, "invalid_provider_stream")
            return Stream(events(upstream, model, meter, hide_usage), stack)
        if mime != "application/json":
            return failure(502, "invalid_provider_response")
        raw = b"".join([part async for part in bounded(upstream)])
        body = json.loads(raw, object_pairs_hook=unique_object)
        usage = capture_usage(body, meter)
        if decision:
            result = decision_result(body, data["questions"])
        else:
            result = (
                grok_responses.result(body, model)
                if responses
                else public_result(body, model, usage=usage)
            )
        return await self.result(result)
