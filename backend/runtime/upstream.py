"""Send a single admitted provider call and normalize delivery and observations."""

import asyncio
import json
import re
from collections import Counter
from contextlib import AsyncExitStack, aclosing
from dataclasses import dataclass

import codex_chat
import content_files
import failover
import grok_responses
import httpx
import openai_batch
import openai_images
import openai_video
import openrouter_audio
import openrouter_images
import openrouter_video
import searxng
from async_work import compute, decode, json_response
from chat_output import (
    Stream,
    capture_usage,
    error_details,
    events,
    metadata,
    public_result,
)
from chat_protocol import decision_result, failure
from connection_usage import header_quota
from contracts import unique_object
from endpoints import provider_transport
from execution import Execution
from pool import ModelMissing
from token_policy import Meter
from video_delivery import VideoError

from catalog import bounded


@dataclass(slots=True)
class ProviderCall:
    model: str
    meter: Meter | None
    run: Execution | None
    stack: AsyncExitStack
    delivery: content_files.Delivery | None = None
    blocked_image: str | None = None

    @property
    def public_model(self):
        return (
            self.run.report["requested"] if self.run and self.run.alias else self.model
        )

    async def result(self, body, size=0, *, checked_media=False):
        if self.run and self.run.alias and failover.empty(body):
            self.meter.observation.failure = "empty_response"
            self.meter.observation.status = 502
            return failure(502, "invalid_provider_response")
        body.update(searxng.evidence(self.meter))
        if self.blocked_image and any(
            (choice.get("message") or {}).get("images")
            for choice in body.get("choices", [])
        ):
            if self.meter:
                self.meter.observation.status = 403
                self.meter.observation.success = False
            return failure(403, self.blocked_image)
        try:
            size += await content_files.finish(
                body, self.delivery, checked_media=checked_media
            )
        except content_files.FileProblem as exc:
            if self.meter:
                self.meter.observation.status = 502
                self.meter.observation.success = False
            return failure(502, str(exc))
        if self.meter:
            observation = self.meter.observation
            choices = body.get("choices") or []
            message = (choices[0].get("message") or {}) if choices else {}
            observation.images = max(
                observation.images, len(message.get("images") or [])
            )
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
                await compute(observation.check_output)
        if self.run and self.run.alias:
            body["model"] = self.public_model
        return await json_response(
            body, size=size, headers={"Cache-Control": "no-store"}
        )

    async def prepare_codex(self, data, pool, pin):
        try:
            prepared = await compute(codex_chat.translate, data, self.model)
        except (TypeError, ValueError, RecursionError):
            return failure(400, "unsupported_codex_request")
        # Metered calls need the account identity before admission. Unmetered
        # turns acquire and release their own account in codex_chat.generate.
        if not self.meter:
            return prepared
        try:
            account = await pool.acquire(pin, self.model)
        except ModelMissing:
            return failure(503, "codex_model_not_listed")
        if account is None:
            return failure(503, "codex_unavailable")

        def release_account():
            account.active -= 1

        self.stack.callback(release_account)
        self.meter.selected_account = account
        self.meter.connection = account.name
        return prepared

    async def codex(self, data, pool, pin, prepared, image_blocks):
        # Search evidence is added after admission, invalidating the original turn.
        if prepared is None:
            prepared = await compute(codex_chat.translate, data, self.model)
        thread, turn = prepared
        model, meter, stack = self.model, self.meter, self.stack
        usage = meter.stats if meter else {}
        meta = metadata(model)
        searches = meter.searches if meter else set()
        source = codex_chat.generate(
            pool, pin, thread, turn, usage, searches, meter, image_blocks=image_blocks
        )
        await stack.enter_async_context(aclosing(source))
        try:
            first = await anext(source)
            if meter:
                meter.observation.token()
            if data.get("stream"):
                include = data.get("stream_options") == {"include_usage": True}
                return Stream(
                    codex_chat.stream(
                        first,
                        source,
                        {**meta, "model": self.public_model},
                        usage,
                        include,
                        searches,
                        meter,
                    ),
                    stack,
                )
            parts = [first]
            async for part in source:
                parts.append(part)
            text = "".join(p for p in parts if isinstance(p, str))
            images = [p for p in parts if isinstance(p, dict)]
            message = {"role": "assistant", "content": text}
            if images:
                message["images"] = images
            result = {
                **meta,
                "object": "chat.completion",
                "web_search_calls": len(searches),
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": "stop",
                    }
                ],
            }
            if meter:
                result["web_operations"] = dict(Counter(meter.operations.values()))
            if usage:
                result["usage"] = usage
            size = len(text) + sum(len(i["image_url"]["url"]) for i in images)
            return await self.result(result, size, checked_media=True)
        except ModelMissing:
            return failure(503, "codex_model_not_listed")
        except codex_chat.Unavailable:
            return failure(503, "codex_unavailable")
        except TimeoutError:
            if meter:
                meter.observation.status = 504
                meter.observation.failure = "timeout"
            return failure(504, "provider_timeout")
        except codex_chat.Rejection as exc:
            if meter:
                meter.observation.status = exc.status
                meter.observation.failure = exc.cause
            return failure(
                exc.status,
                exc.code,
                meter.retry_after if meter and exc.status == 429 else None,
            )
        except (StopAsyncIteration, *codex_chat.ERRORS) as exc:
            if meter:
                meter.observation.status = 502
                meter.observation.failure = (
                    "empty_response"
                    if isinstance(exc, StopAsyncIteration)
                    else "invalid_response"
                    if not isinstance(exc, (OSError, codex_chat.WebSocketException))
                    else "interrupted"
                    if meter.observation.dispatched
                    else "connection_error"
                )
            return failure(502, "codex_turn_failed")

    async def http(
        self,
        data,
        *,
        url,
        headers,
        tls,
        source_name,
        provider,
        support,
        sockets,
        transport,
        decision,
        include_usage,
        policy,
    ):
        meter = self.meter
        responses = support.protocol == "responses"
        hide_usage = False
        if (
            not responses
            and meter
            and data.get("stream")
            and (policy.budget or support.usage is True)
        ):
            hide_usage = data.get("stream_options") != {"include_usage": True}
            data["stream_options"] = {"include_usage": True}
        try:
            # Request-scoped clients never share cookies or credentials.
            if sockets and meter and transport is None:
                outbound = sockets.borrow(
                    self.stack,
                    (meter.owner, meter.revision, meter.project, source_name),
                    provider,
                    tls,
                )
            else:
                outbound = provider_transport(provider, tls, transport)
            response = await self._send_http(
                data,
                url=url,
                headers=headers,
                transport=outbound,
                tls=tls,
                decision=decision,
                responses=responses,
                video=support.protocol if support.video_only else None,
                image=support.protocol if support.image_only else None,
                openai=provider.openai_api,
                include_usage=include_usage,
                hide_usage=hide_usage,
            )
            if meter and meter.run and meter.role != "answer":
                # Auxiliary calls also need the router's status before settlement.
                meter.call["status"] = response.status_code
            return response
        except (httpx.HTTPError, OSError, ValueError):
            return failure(503, "provider_unavailable")

    async def _send_http(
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
        video=None,
        image=None,
        openai=False,
    ):
        meter, stack = self.meter, self.stack
        try:
            client = await stack.enter_async_context(
                httpx.AsyncClient(
                    transport=transport,
                    verify=tls,
                    trust_env=False,
                    follow_redirects=False,
                    timeout=httpx.Timeout(300 if image else 90, connect=5),
                )
            )
            if self.run and self.run.batch:
                if (
                    not openai
                    or decision
                    or image
                    or video
                    or responses
                    or data.get("stream")
                ):
                    return failure(400, "batch_unsupported")
                try:
                    body = await openai_batch.generate(client, headers, meter, data)
                except openai_batch.BatchError as exc:
                    code = str(exc)
                    meter.observation.status = {
                        "workspace_changed": 409,
                        "execution_expired": 409,
                        "invalid_api_key": 401,
                    }.get(code, 502)
                    return failure(meter.observation.status, code)
                usage = capture_usage(body, meter)
                answer = public_result(body, self.model, usage=usage)
                return await self.result(answer, len(await compute(json.dumps, body)))
            if video:
                usage = {}
                try:
                    prompt = data["messages"][0]["content"]
                    options = data.get("video", {})
                    if video == "openai_hosted":
                        clip, usage = await openai_video.generate(
                            client,
                            headers,
                            meter,
                            self.model,
                            prompt,
                            options,
                            data.get("max_completion_tokens", data.get("max_tokens")),
                        )
                    else:
                        clip = await openrouter_video.generate(
                            client, headers, meter, self.model, prompt, options
                        )
                except VideoError as exc:
                    status = {
                        "workspace_changed": 409,
                        "execution_expired": 409,
                        "invalid_api_key": 401,
                    }.get(exc.code, 502)
                    if meter:
                        meter.observation.status = status
                    return failure(
                        status, exc.code, provider_status=exc.provider_status
                    )
                answer = {
                    **metadata(self.model),
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "videos": [clip],
                            },
                        }
                    ],
                }
                if usage:
                    answer["usage"] = usage
                return await self.result(
                    answer, len(clip["video_url"]["url"]), checked_media=True
                )
            async with asyncio.timeout(310 if image else 120):
                payload = await compute(
                    json.dumps,
                    data,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                )
                if meter:
                    meter.dispatch()
                upstream = await stack.enter_async_context(
                    client.stream(
                        "POST",
                        url,
                        content=payload.encode(),
                        headers={**headers, "Content-Type": "application/json"},
                    )
                )
                return await self.receive(
                    upstream,
                    data,
                    decision,
                    responses,
                    include_usage,
                    hide_usage,
                    image,
                    openai,
                )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            status = 504 if isinstance(exc, httpx.TimeoutException) else 502
            if meter:
                meter.observation.status = status
                meter.observation.failure = "connection_error"
                if not (image or video or self.run and self.run.batch):
                    meter.sent = False
            return failure(
                status, "provider_timeout" if status == 504 else "provider_unavailable"
            )
        except (httpx.TimeoutException, TimeoutError):
            if meter:
                meter.observation.status = 504
                meter.observation.failure = "timeout"
            return failure(504, "provider_timeout")
        except (
            httpx.HTTPError,
            ValueError,
            RecursionError,
            OverflowError,
            TypeError,
        ) as exc:
            if meter:
                meter.observation.status = 502
                meter.observation.failure = meter.observation.failure or (
                    "interrupted"
                    if isinstance(exc, httpx.HTTPError)
                    else "invalid_response"
                )
            return failure(502, "invalid_provider_response")

    async def receive(
        self,
        upstream,
        data,
        decision,
        responses,
        include_usage,
        hide_usage,
        image,
        openai,
    ):
        model, meter, stack = self.model, self.meter, self.stack
        status = upstream.status_code
        if not 100 <= status <= 599:
            return failure(502, "invalid_provider_response")
        if meter:
            # The router may translate this status or reject a malformed 200
            # later. Preserve the real HTTP response independently of either.
            meter.observation.provider_status = status
            meter.observation.status = status
        if meter and status in (200, 429):
            meter.report = header_quota(upstream.headers, model)
        if status != 200:
            detail = await error_details(upstream, meter, openai=openai)
            if (
                meter
                and meter.observation.failure == "model_unavailable"
                and not meter.stats
            ):
                meter.sent = False
            if status in (400, 422, 429):
                delay = upstream.headers.get("retry-after", "")
                if meter:
                    meter.sent = bool(meter.stats)
                return failure(
                    status,
                    "provider_rejected_request",
                    int(delay)
                    if status == 429 and re.fullmatch("[0-9]{1,8}", delay)
                    else None,
                    provider_status=status,
                    provider_error=detail,
                )
            return failure(
                502,
                "provider_unavailable",
                provider_status=status,
                provider_error=detail,
            )
        if meter:
            meter.sent = True
        if upstream.headers.get("content-encoding", "identity") != "identity":
            return failure(502, "unexpected_encoding")
        mime = upstream.headers.get("content-type", "").split(";")[0].strip().lower()
        if meter and not mime:
            # An empty HTTP 200 often has no Content-Type at all.
            meter.observation.failure = (
                "invalid_response"
                if await anext(bounded(upstream), None)
                else "empty_response"
            )
            raise ValueError
        if data.get("audio", {}).get("format") == "pcm16":
            if mime != "text/event-stream":
                return failure(502, "invalid_provider_stream")
            result = await openrouter_audio.collect(upstream, model, meter)
            message = result["choices"][0]["message"]
            size = len((message.get("audio") or {}).get("data", "")) + len(
                message.get("content") or ""
            )
            return await self.result(result, size, checked_media=True)
        if responses and mime == "text/event-stream":
            if data.get("stream"):
                return Stream(
                    grok_responses.stream(
                        upstream,
                        model,
                        meter,
                        include_usage,
                        public_model=self.public_model,
                        openai=openai,
                    ),
                    stack,
                )
            result = await grok_responses.collect(upstream, model, meter, openai=openai)
            return await self.result(
                result, len(result["choices"][0]["message"]["content"] or "")
            )
        if data.get("stream") and mime == "text/event-stream":
            return Stream(
                events(
                    upstream,
                    model,
                    meter,
                    hide_usage,
                    alias=self.public_model if self.run and self.run.alias else None,
                ),
                stack,
            )
        if mime != "application/json":
            if meter:
                meter.observation.failure = "invalid_response"
            return failure(
                502,
                "invalid_provider_stream"
                if data.get("stream")
                else "invalid_provider_response",
            )
        raw = b"".join([part async for part in bounded(upstream)])
        if meter and not raw.strip():
            meter.observation.failure = "empty_response"
            raise ValueError
        body = await decode(raw, object_pairs_hook=unique_object)
        usage = capture_usage(body, meter)
        if meter and isinstance(body, dict):
            if body.get("error"):
                failover.in_band(meter, body)
                status = meter.observation.status
                return failure(
                    status if status in (400, 422, 429, 504) else 502, "upstream_error"
                )
            if not (decision or image or responses) and failover.empty(body):
                meter.observation.failure = "empty_response"
        # A provider may send a JSON error instead of the requested event
        # stream. Classify it above, but never substitute JSON for an answer.
        if data.get("stream"):
            if meter and not meter.observation.failure:
                meter.observation.failure = "invalid_response"
            return failure(502, "invalid_provider_stream")
        if image:
            via_tool = image == "openai_responses_image"
            try:
                if image == "openrouter_images":
                    picture = await openrouter_images.checked_image(body, data)
                else:
                    picture = await openai_images.checked_image(
                        body,
                        responses=via_tool,
                        options=data["tools"][0] if via_tool else data,
                        preserve=self.delivery.preserve if self.delivery else None,
                    )
            except content_files.FileProblem as exc:
                if meter:
                    meter.observation.status = 502
                    meter.observation.success = False
                return failure(502, str(exc))
            answer = {
                **metadata(model),
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "images": [picture],
                        },
                    }
                ],
            }
            if usage:
                answer["usage"] = usage
            return await self.result(answer, len(raw), checked_media=True)
        if decision:
            result = decision_result(body, data["questions"])
        else:
            result = (
                grok_responses.result(body, model, openai=openai, meter=meter)
                if responses
                else public_result(body, model, usage=usage)
            )
        return await self.result(result, len(raw))
