"""Send a single admitted provider call and normalize delivery and observations."""

import asyncio
import json
import re
from collections import Counter
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack, aclosing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from concurrency.async_work import compute, decode, json_response
from fastapi import Response
from identity.token_policy import Meter
from inference import failover, searxng
from inference.execution import Execution
from inference.pool import ModelMissing
from jobs import openai_batch
from media import (
    content_files,
    image_generation,
    openai_video,
    openrouter_audio,
    openrouter_video,
    speech,
    transcription,
)
from media.video_delivery import VideoError
from observability.connection_usage import header_quota
from protocols import claude_output, codex_chat, embeddings, grok_responses, moderation
from protocols import output as native_output
from protocols import registry, rerank, scoring
from protocols.chat_output import (
    Stream,
    capture_usage,
    error_details,
    events,
    metadata,
    public_result,
)
from protocols.chat_protocol import decision_result, failure
from protocols.contracts import unique_object
from protocols.streaming import translated_stream
from providers.embedding import EmbeddingExchange
from providers.endpoints import provider_transport
from providers.speech import SpeechAdapter
from providers.transcription import TranscriptionAdapter
from providers.transport import bounded
from websockets.exceptions import WebSocketException

EVENT_STREAM_TYPE = "text/event-stream"

type Payload = dict[str, Any]

if TYPE_CHECKING:
    from ssl import SSLContext

    from config.settings import Provider
    from identity.token_policy import Policy
    from inference.pool import Pool
    from providers import Capabilities
    from providers.endpoints import Connections


def _completion(meta: Payload, message: Payload, usage: Payload) -> Payload:
    answer = {
        **meta,
        "object": "chat.completion",
        "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
    }
    if usage:
        answer["usage"] = usage
    return answer


@dataclass(slots=True)
class ProviderCall:
    model: str
    meter: Meter | None
    run: Execution | None
    stack: AsyncExitStack
    delivery: content_files.Delivery | None = None
    blocked_image: str | None = None
    native: registry.Native | None = None
    transcription_adapter: TranscriptionAdapter | None = None
    audio_upload: tuple[str, bytes, str] | None = None
    return_documents: bool = False
    transcription_format: str = "json"
    speech_adapter: SpeechAdapter | None = None
    embedding: EmbeddingExchange | None = None
    quota_caps: dict[str, int] | None = None

    @property
    def passthrough(self) -> registry.Native | None:
        return self.native if self.native and not self.native.translated else None

    @property
    def public_model(self) -> str:
        return (
            self.run.report["requested"] if self.run and self.run.alias else self.model
        )

    def _reject_output(self, status: int, code: str) -> Response:
        if self.meter:
            self.meter.observation.status = status
            self.meter.observation.success = False
        return failure(status, code)

    async def _observe_result(self, body: Payload, meter: Meter) -> None:
        observation = meter.observation
        choices = body.get("choices") or []
        message = (choices[0].get("message") or {}) if choices else {}
        observation.images = max(observation.images, len(message.get("images") or []))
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

    async def result(
        self, body: dict[str, Any], size: int = 0, *, checked_media: bool = False
    ) -> Response:
        if self.run and self.run.alias and failover.empty(body):
            if self.meter:
                self.meter.observation.failure = "empty_response"
            return self._reject_output(502, "invalid_provider_response")
        body.update(searxng.evidence(self.meter))
        if self.blocked_image and any(
            (choice.get("message") or {}).get("images")
            for choice in body.get("choices", [])
        ):
            return self._reject_output(403, self.blocked_image)
        try:
            size += await content_files.finish(
                body, self.delivery, checked_media=checked_media
            )
        except content_files.FileProblem as exc:
            return self._reject_output(502, content_files.problem_code(exc))
        if self.native:
            translated = native_output.translate(body, self.native, self.public_model)
        if self.meter:
            await self._observe_result(body, self.meter)
        if self.native:
            return await native_output.deliver(
                translated,
                size,
                self.native,
                self.meter,
                stored_id=translated["id"] if self.native.body.get("store") else None,
            )
        if self.run and self.run.alias:
            body["model"] = self.public_model
        return await json_response(
            body, size=size, headers={"Cache-Control": "no-store"}
        )

    def stream(
        self, source: AsyncGenerator[str, None], stack: AsyncExitStack
    ) -> Response:
        if self.native and self.native.translated:
            return translated_stream(
                source, stack, self.native, self.meter, self.public_model
            )
        return Stream(source, stack)

    async def prepare_codex(
        self, data: Payload, pool: "Pool", pin: str | frozenset[str] | None
    ) -> Response | tuple[Payload, Payload]:
        try:
            prepared = await compute(codex_chat.translate, data, self.model)
        except (TypeError, ValueError, RecursionError):
            return failure(400, "unsupported_codex_request")
        # Metered calls need the account identity before admission. Unmetered
        # turns acquire and release their own account in codex_chat.generate.
        if not self.meter:
            return prepared
        try:
            if self.run and not self.run.alias:
                account = await pool.acquire_direct(pin, self.model)
            else:
                account = await pool.acquire(pin, self.model)
        except ModelMissing:
            return failure(503, "codex_model_not_listed")
        if account is None:
            return failure(503, "codex_unavailable")

        def release_account() -> None:
            account.active -= 1

        self.stack.callback(release_account)
        self.meter.selected_account = account
        self.meter.connection = account.name
        return prepared

    def _include_usage(self, data: Payload) -> bool:
        return bool(self.native) or data.get("stream_options") == {
            "include_usage": True
        }

    async def codex(
        self,
        data: dict[str, Any],
        pool: "Pool|None",
        pin: str,
        prepared: tuple[dict[str, Any], dict[str, Any]] | None,
        image_blocks: dict[str, str],
    ) -> Response:
        # Search evidence is added after admission, invalidating the original turn.
        if prepared is None:
            prepared = await compute(codex_chat.translate, data, self.model)
        thread, turn = prepared
        model, meter, stack = self.model, self.meter, self.stack
        usage = meter.stats if meter else {}
        meta = metadata(model)
        searches = meter.searches if meter else set()
        source = codex_chat.generate(
            pool,
            pin,
            thread,
            turn,
            usage,
            searches,
            meter,
            image_blocks=image_blocks,
            quota_caps=self.quota_caps,
        )
        await stack.enter_async_context(aclosing(source))
        try:
            first = await anext(source)
            if meter:
                meter.observation.token()
            if data.get("stream"):
                include = self._include_usage(data)
                return self.stream(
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
            return await self._codex_result(first, source, meta, usage, searches)
        except ModelMissing:
            return failure(503, "codex_model_not_listed")
        except codex_chat.Unavailable:
            return failure(503, "codex_unavailable")
        except TimeoutError:
            return self._codex_failure(504, "provider_timeout", "timeout")
        except codex_chat.Rejection as exc:
            return self._codex_failure(exc.status, exc.code, exc.cause)
        except StopAsyncIteration:
            return self._codex_failure(502, "codex_turn_failed", "empty_response")
        except (OSError, WebSocketException):
            dispatched = meter and meter.observation.dispatched
            return self._codex_failure(
                502,
                "codex_turn_failed",
                "interrupted" if dispatched else "connection_error",
            )
        except codex_chat.ERRORS:
            return self._codex_failure(502, "codex_turn_failed", "invalid_response")

    def _codex_failure(self, status: int, code: str, cause: str | None) -> Response:
        meter = self.meter
        if meter:
            meter.observation.status = status
            meter.observation.failure = cause
        return failure(
            status, code, meter.retry_after if meter and status == 429 else None
        )

    async def _codex_result(
        self,
        first: codex_chat.Fragment,
        source: AsyncIterator[codex_chat.Fragment],
        meta: dict[str, Any],
        usage: dict[str, Any],
        searches: set[str],
    ) -> Response:
        parts = [first]
        async for part in source:
            parts.append(part)
        text = "".join(p for p in parts if isinstance(p, str))
        images = [p for p in parts if isinstance(p, dict)]
        message: dict[str, Any] = {"role": "assistant", "content": text}
        if images:
            message["images"] = images
        result = _completion(meta, message, usage)
        result["web_search_calls"] = len(searches)
        if self.meter:
            result["web_operations"] = dict(Counter(self.meter.operations.values()))
        size = len(text) + sum(len(i["image_url"]["url"]) for i in images)
        return await self.result(result, size, checked_media=True)

    async def http(
        self,
        data: dict[str, Any],
        *,
        url: str,
        headers: dict[str, str],
        tls: "SSLContext",
        source_name: str | None,
        provider: "Provider",
        support: "Capabilities",
        sockets: "Connections|None",
        transport: httpx.AsyncBaseTransport | None,
        decision: bool,
        include_usage: bool,
        policy: "Policy|None",
    ) -> Response:
        meter = self.meter
        hide_usage = False
        if support.automatic_stream_usage and data.get("stream"):
            # Cerebras includes usage in the final event without stream_options.
            hide_usage = data.pop("stream_options", None) != {"include_usage": True}
        elif (
            support.protocol not in ("responses", "messages")
            and meter
            and data.get("stream")
            and ((policy and policy.budget) or support.usage is True)
        ):
            hide_usage = data.get("stream_options") != {"include_usage": True}
            data["stream_options"] = {"include_usage": True}
        try:
            # Request-scoped clients never share cookies or credentials.
            if sockets and meter and source_name is not None and transport is None:
                outbound = sockets.borrow(
                    self.stack,
                    (meter.owner, meter.revision, meter.project, source_name),
                    provider,
                    tls,
                )
            else:
                outbound = provider_transport(provider, tls, transport)
            response: Response
            response = await self._send_http(
                data,
                url=url,
                headers=headers,
                provider=provider,
                transport=outbound,
                tls=tls,
                decision=decision,
                protocol=support.protocol,
                video=support.protocol if support.video_only else None,
                image=support.protocol if support.image_only else None,
                openai=provider.openai_api,
                include_usage=include_usage or bool(self.native),
                hide_usage=hide_usage,
            )
            if meter and meter.run and meter.role != "answer":
                # Auxiliary calls also need the router's status before settlement.
                meter.call["status"] = response.status_code
            return response
        except (httpx.HTTPError, OSError, ValueError):
            return failure(503, "provider_unavailable")

    def _job_failure(self, code: str, provider_status: int | None = None) -> Response:
        status = {
            "workspace_changed": 409,
            "execution_expired": 409,
            "invalid_api_key": 401,
        }.get(code, 502)
        if self.meter:
            self.meter.observation.status = status
        return failure(status, code, provider_status=provider_status)

    async def _batch(
        self, client: httpx.AsyncClient, headers: dict[str, str], data: Payload
    ) -> Response:
        meter = self.meter
        if meter is None:
            return failure(503, "configuration_unavailable")
        try:
            body = await openai_batch.generate(client, headers, meter, data)
        except openai_batch.BatchError as exc:
            code = next(
                (
                    known
                    for known in (
                        "invalid_batch_response",
                        "batch_rejected",
                        "batch_failed",
                        "batch_expired",
                        "batch_cancelled",
                        "invalid_api_key",
                        "workspace_changed",
                        "execution_expired",
                        "token_budget_exhausted",
                        "token_budget_pending",
                    )
                    if exc.args == (known,)
                ),
                "batch_failed",
            )
            return self._job_failure(code)
        usage = capture_usage(body, meter)
        answer = public_result(body, self.model, usage=usage)
        return await self.result(answer, len(await compute(json.dumps, body)))

    async def _video(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        data: Payload,
        video: str,
    ) -> Response:
        meter = self.meter
        usage: Payload = {}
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
            return self._job_failure(exc.code, exc.provider_status)
        return await self._media_result(
            "videos", clip, usage, len(clip["video_url"]["url"])
        )

    async def _media_result(
        self, field: str, item: Payload, usage: Payload, size: int
    ) -> Response:
        message = {"role": "assistant", "content": None, field: [item]}
        answer = _completion(metadata(self.model), message, usage)
        return await self.result(answer, size, checked_media=True)

    async def _post_options(
        self,
        protocol: str,
        provider: "Provider | None",
        data: Payload,
        headers: dict[str, str],
    ) -> Payload:
        if protocol == "transcription":
            if (
                provider is None
                or self.transcription_adapter is None
                or self.audio_upload is None
            ):
                raise ValueError("Missing transcription adapter or audio upload")
            return await compute(
                self.transcription_adapter.transcription_options,
                provider,
                data,
                self.audio_upload,
                headers,
            )
        payload = await compute(
            json.dumps,
            data,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        return {
            "content": payload.encode(),
            "headers": {**headers, "Content-Type": "application/json"},
        }

    def _connect_error(
        self, exc: httpx.HTTPError, image: str | None, video: str | None
    ) -> Response:
        meter = self.meter
        status = 504 if isinstance(exc, httpx.TimeoutException) else 502
        if meter:
            meter.observation.status = status
            meter.observation.failure = "connection_error"
            if not (image or video or (self.run and self.run.batch)):
                meter.sent = False
        return failure(
            status, "provider_timeout" if status == 504 else "provider_unavailable"
        )

    def _invalid_response(self, exc: Exception) -> Response:
        meter = self.meter
        if meter:
            meter.observation.status = 502
            meter.observation.failure = meter.observation.failure or (
                "interrupted"
                if isinstance(exc, httpx.HTTPError)
                else "invalid_response"
            )
        return failure(502, "invalid_provider_response")

    async def _send_http(
        self,
        data: Payload,
        *,
        url: str,
        headers: dict[str, str],
        transport: httpx.AsyncBaseTransport | None,
        tls: "SSLContext",
        decision: bool,
        protocol: str,
        include_usage: bool,
        hide_usage: bool,
        provider: "Provider|None" = None,
        video: str | None = None,
        image: str | None = None,
        openai: bool = False,
    ) -> Response:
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
                    or protocol == "responses"
                    or data.get("stream")
                ):
                    return failure(400, "batch_unsupported")
                return await self._batch(client, headers, data)
            if video:
                return await self._video(client, headers, data, video)
            async with asyncio.timeout(310 if image else 120):
                options = await self._post_options(protocol, provider, data, headers)
                if meter:
                    meter.dispatch()
                upstream = await stack.enter_async_context(
                    client.stream(
                        "POST",
                        url,
                        **options,
                    )
                )
                return await self.receive(
                    upstream,
                    data,
                    decision,
                    protocol,
                    include_usage,
                    hide_usage,
                    image,
                    openai,
                )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            return self._connect_error(exc, image, video)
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
            return self._invalid_response(exc)

    async def _response_type(
        self, upstream: httpx.Response, openai: bool
    ) -> str | Response:
        model, meter = self.model, self.meter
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
            return await self._http_error(upstream, openai)
        if meter:
            meter.sent = True
        if upstream.headers.get("content-encoding", "identity") != "identity":
            return failure(502, "unexpected_encoding")
        mime: str = (
            upstream.headers.get("content-type", "").split(";")[0].strip().lower()
        )
        if meter and not mime:
            # An empty HTTP 200 often has no Content-Type at all.
            meter.observation.failure = (
                "invalid_response"
                if await anext(bounded(upstream), None)
                else "empty_response"
            )
            raise ValueError
        return mime

    async def _specialist(
        self, upstream: httpx.Response, protocol: str, data: Payload, mime: str
    ) -> Response | None:
        model, meter, stack = self.model, self.meter, self.stack
        if protocol == "moderation":
            return await scoring.receive(
                upstream, mime, data, self, moderation.normalize
            )
        if protocol == "rerank":
            return await scoring.receive(upstream, mime, data, self, rerank.normalize)
        if protocol == "transcription":
            return await transcription.receive(upstream, mime, self)
        if protocol == "speech":
            return await speech.receive(upstream, mime, self)
        if protocol == "embeddings":
            return await embeddings.receive(upstream, mime, data, self)
        if native := self.passthrough:
            return await native_output.receive(
                upstream,
                mime,
                data,
                native,
                meter,
                stack,
                routed=bool(self.run and self.run.alias),
            )
        if data.get("audio", {}).get("format") == "pcm16":
            if mime != EVENT_STREAM_TYPE:
                return failure(502, "invalid_provider_stream")
            result = await openrouter_audio.collect(upstream, model, meter)
            message = result["choices"][0]["message"]
            size = len((message.get("audio") or {}).get("data", "")) + len(
                message.get("content") or ""
            )
            return await self.result(result, size, checked_media=True)
        return None

    async def receive(
        self,
        upstream: httpx.Response,
        data: Payload,
        decision: bool,
        protocol: str,
        include_usage: bool,
        hide_usage: bool,
        image: str | None,
        openai: bool,
    ) -> Response:
        mime = await self._response_type(upstream, openai)
        if isinstance(mime, Response):
            return mime
        special = await self._specialist(upstream, protocol, data, mime)
        if special is not None:
            return special
        if mime == EVENT_STREAM_TYPE and (
            protocol == "responses" or data.get("stream")
        ):
            return await self._receive_events(
                upstream, data, protocol, include_usage, hide_usage, openai
            )
        if mime != "application/json":
            return self._invalid_type(bool(data.get("stream")))
        return await self._receive_json(
            upstream, data, decision, protocol, image, openai
        )

    async def _receive_events(
        self,
        upstream: httpx.Response,
        data: Payload,
        protocol: str,
        include_usage: bool,
        hide_usage: bool,
        openai: bool,
    ) -> Response:
        model, meter, stack = self.model, self.meter, self.stack
        if protocol == "messages":
            return self.stream(
                claude_output.stream(
                    upstream, data, self.public_model, meter, include_usage
                ),
                stack,
            )
        if protocol == "responses":
            if data.get("stream"):
                return self.stream(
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
        return self.stream(
            events(
                upstream,
                model,
                meter,
                hide_usage,
                alias=self.public_model if self.run and self.run.alias else None,
                translated=bool(self.native and self.native.translated)
                or bool(data.get("tools")),
            ),
            stack,
        )

    def _invalid_type(self, streaming: bool) -> Response:
        if self.meter:
            self.meter.observation.failure = "invalid_response"
        return failure(
            502, "invalid_provider_stream" if streaming else "invalid_provider_response"
        )

    async def _http_error(self, upstream: httpx.Response, openai: bool) -> Response:
        meter, status = self.meter, upstream.status_code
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
                (
                    int(delay)
                    if status == 429 and re.fullmatch(r"(?a)\d{1,8}", delay)
                    else None
                ),
                provider_status=status,
                provider_error=detail,
            )
        return failure(
            502,
            "provider_unavailable",
            provider_status=status,
            provider_error=detail,
        )

    def _json_failure(
        self, body: object, *, chat: bool, streaming: bool
    ) -> Response | None:
        meter = self.meter
        if meter and isinstance(body, dict):
            if body.get("error"):
                failover.in_band(meter, body)
                status = meter.observation.status
                return failure(
                    status if status in (400, 422, 429, 504) else 502, "upstream_error"
                )
            if chat and failover.empty(body):
                meter.observation.failure = "empty_response"
        # A provider may send a JSON error instead of the requested event
        # stream. Classify it above, but never substitute JSON for an answer.
        if streaming:
            if meter and not meter.observation.failure:
                meter.observation.failure = "invalid_response"
            return failure(502, "invalid_provider_stream")
        return None

    async def _receive_json(
        self,
        upstream: httpx.Response,
        data: Payload,
        decision: bool,
        protocol: str,
        image: str | None,
        openai: bool,
    ) -> Response:
        responses = protocol == "responses"
        model, meter = self.model, self.meter
        raw = b"".join([part async for part in bounded(upstream)])
        if meter and not raw.strip():
            meter.observation.failure = "empty_response"
            raise ValueError
        body = await decode(raw, object_pairs_hook=unique_object)
        if (
            protocol == "messages"
            and not data.get("stream")
            and isinstance(body, dict)
            and "error" not in body
        ):
            try:
                result = claude_output.result(body, data, meter)
            except (KeyError, AttributeError) as exc:
                raise ValueError from exc
            return await self.result(result, len(raw))
        usage = capture_usage(body, meter)
        error = self._json_failure(
            body,
            chat=not (decision or image or responses),
            streaming=bool(data.get("stream")),
        )
        if error is not None:
            return error
        if image:
            return await self._image_result(image, body, data, usage, len(raw))
        if decision:
            result = decision_result(body, data["questions"])
        else:
            result = (
                grok_responses.result(body, model, openai=openai, meter=meter)
                if responses
                else public_result(
                    body,
                    model,
                    usage=usage,
                    translated=bool(self.native and self.native.translated)
                    or bool(data.get("tools")),
                )
            )
        return await self.result(result, len(raw))

    async def _image_result(
        self, image: str, body: object, data: Payload, usage: Payload, size: int
    ) -> Response:
        try:
            picture = await image_generation.checked_result(
                body,
                data,
                via_tool=image == "openai_responses_image",
                preserve=self.delivery.preserve if self.delivery else None,
            )
        except content_files.FileProblem as exc:
            return self._reject_output(502, content_files.problem_code(exc))
        return await self._media_result("images", picture, usage, size)
