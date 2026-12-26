"""Validate a provider request, prepare its transport and dispatch after admission."""

import ssl
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Literal

import httpx
from concurrency.async_work import compute
from config.settings import FeaturePolicy, Settings
from fastapi.responses import JSONResponse, Response
from inference import searxng
from media import image_inputs, openai_images, openrouter_images, speech
from protocols import claude_messages, grok_responses, moderation, rerank
from protocols.base import Payload
from protocols.chat_protocol import (
    denied_feature,
    failure,
    image_output_blocks,
)
from providers import Capabilities
from providers.anthropic import Anthropic
from providers.embedding import EmbeddingExchange
from providers.registry import catalog_adapter
from providers.upstream import ProviderCall

from catalog import Headers, resolve_headers

from . import counting
from .admission import CallAdmission, require_headers

if TYPE_CHECKING:
    from contextlib import AsyncExitStack
    from typing import Any

    from config.settings import Project
    from fastapi import Request
    from httpx import AsyncBaseTransport
    from identity.token_policy import Meter, Policy
    from inference.completions import Admission
    from inference.execution import Execution
    from inference.pool import Pool
    from media.content_files import Delivery
    from protocols.registry import Native
    from starlette.types import Scope


def token_limit(data: Payload, maximum: int) -> int | JSONResponse:
    if "max_tokens" in data and "max_completion_tokens" in data:
        return failure(400, "conflicting_token_limits")
    limit = data.get("max_tokens", data.get("max_completion_tokens", maximum))
    if type(limit) is not int or not 0 < limit <= maximum:
        return failure(400, "invalid_token_limit")
    return limit


def responses_error(support: "Capabilities", data: "dict[str, Any]") -> str:
    if support.responses_search and "web_search_options" not in data:
        return "unsupported_openai_responses_request"
    return (
        "unsupported_openai_search_request"
        if support.responses_search
        else "unsupported_grok_request"
    )


@dataclass(frozen=True, slots=True, repr=False)
class PreparedHTTP:
    url: str
    headers: dict[str, str]
    tls: ssl.SSLContext
    support: Capabilities
    data: Payload
    include_usage: bool
    token_field: str
    translated: Payload | None

    def payload(self, data: Payload, *, external_search: bool) -> Payload:
        if self.translated is None:
            return data
        # Search adds evidence after admission, invalidating the preflight translation.
        if self.support.protocol == "messages":
            # Prompt cache policy can add a breakpoint after preflight.
            if external_search or data["messages"] is not self.data["messages"]:
                return claude_messages.translate(data, self.token_field)
            return self.translated
        if external_search:
            return grok_responses.translate(data, self.token_field)
        return self.translated


async def _prepare_provider_payload(
    original: Payload,
    support: Capabilities,
    url: str,
    token_field: str,
    budget: int,
    *,
    decision: bool,
    delivery: "Delivery|None",
) -> tuple[str, Payload]:
    data = dict(original)
    data.pop("max_tokens", None)
    data.pop("max_completion_tokens", None)
    if not decision:
        data[token_field] = budget
    if support.pcm_audio and "audio" in data:
        # OpenRouter accepts only streamed PCM16. The caller still receives a complete WAV.
        data.update(
            stream=True,
            stream_options={"include_usage": True},
            audio={**data["audio"], "format": "pcm16"},
        )
    if support.protocol == "openrouter_images":
        url, data = await compute(openrouter_images.translate, original, support)
    elif support.image_only:
        url, data = await compute(
            openai_images.translate,
            original,
            budget,
            responses=support.protocol == "openai_responses_image",
            opaque=bool(delivery and delivery.opaque),
        )
    elif "image" in data.get("modalities", ()):
        data = image_inputs.chat_request(data)
    return url, data


async def _retrieve_search(
    scope: "Scope", run: "Execution | None", meter: "Meter | None"
) -> str | Response:
    # Only reuse evidence from this execution after normal admission.
    if run and meter and run.retrieval is not None:
        suffix, meter.searxng = run.retrieval
        return suffix
    try:
        started = time.monotonic()
        rows = await searxng.search(scope["search_query"])
    except searxng.SearchError as exc:
        code = next(
            (
                known
                for known in (
                    "searxng_unavailable",
                    "searxng_no_results",
                    "searxng_unconfigured",
                    "search_query_required",
                )
                if exc.args == (known,)
            ),
            "searxng_unavailable",
        )
        return failure(502, code)
    if meter:
        meter.searxng = {
            "duration_ms": round((time.monotonic() - started) * 1000),
            "sources": [{"title": item["title"], "url": item["url"]} for item in rows],
            **({"query": scope["search_query"]} if scope["include_query"] else {}),
        }
        meter.operations["searxng"] = "search"
        if run:
            run.operations += 1
            run.search_attempts += 1
        if error := await meter.recheck():
            return failure(401 if error == "invalid_api_key" else 409, error)
    suffix = searxng.prompt(rows)
    if run and meter and meter.searxng is not None:
        run.retrieval = (suffix, meter.searxng)
    return suffix


@dataclass(frozen=True, slots=True, repr=False)
class ProviderDispatch:
    cfg: Settings
    pool: "Pool | None"
    bindings: Mapping[str, tuple[str, Headers, ssl.SSLContext, str]]
    support_for: Callable[[str, str], Capabilities]
    batch_supported: Callable[[str, str, Payload], bool]
    default_policy: FeaturePolicy
    calls: CallAdmission
    transport: "AsyncBaseTransport | None"

    async def prepare_http(
        self,
        source_name: str,
        original: Payload,
        maximum: int,
        *,
        decision: bool,
        delivery: "Delivery | None",
        native: "Native | None" = None,
    ) -> PreparedHTTP | JSONResponse:
        url, headers, tls, token_field = self.bindings[source_name]
        budget = token_limit(original, maximum)
        if isinstance(budget, JSONResponse):
            return budget
        support = self.support_for(source_name, original["model"]).for_request(original)
        url, data = await _prepare_provider_payload(
            original,
            support,
            url,
            token_field,
            budget,
            decision=decision,
            delivery=delivery,
        )
        translated = None
        include_usage = data.get("stream_options") == {"include_usage": True}
        if native:
            support = replace(support, protocol=native.protocol)
            url = (
                self.cfg.providers[source_name].base_url.rstrip("/") + "/" + native.path
            )
            translated = native.outbound(data["model"], budget)
        elif support.protocol == "messages":
            url = self.cfg.providers[source_name].base_url.rstrip("/") + "/messages"
            try:
                translated = await compute(claude_messages.translate, data, token_field)
            except (TypeError, KeyError, AttributeError, ValueError, RecursionError):
                return failure(400, "unsupported_anthropic_request")
        elif support.protocol == "responses":
            url = self.cfg.providers[source_name].base_url.rstrip("/") + "/responses"
            try:
                translated = grok_responses.translate(data, token_field)
            except (TypeError, KeyError, AttributeError, ValueError):
                return failure(400, responses_error(support, data))
        resolved = await self.authorize_http(headers, support, native)
        if isinstance(resolved, JSONResponse):
            return resolved
        return PreparedHTTP(
            url=url,
            headers=resolved,
            tls=tls,
            support=support,
            data=data,
            include_usage=include_usage,
            token_field=token_field,
            translated=translated,
        )

    @staticmethod
    async def authorize_http(
        headers: Headers, support: Capabilities, native: "Native | None" = None
    ) -> dict[str, str] | JSONResponse:
        # Credential refresh can wait on both the identity provider and database.
        # Revalidate all grants after it, immediately before the actual request.
        try:
            outgoing_headers = await resolve_headers(headers)
        except (ValueError, httpx.HTTPError):
            return failure(503, "provider_credentials_unavailable")
        if support.protocol == "messages":
            outgoing_headers = {**outgoing_headers, **Anthropic.catalog_headers}
            if native and native.version:
                outgoing_headers["anthropic-version"] = native.version
        return outgoing_headers

    def validate(
        self,
        request: "Request",
        project: "Project",
        policy: "Policy | None",
        data: Payload,
        member: str,
        decision: bool,
        run: "Execution|None",
    ) -> dict[str, bool] | JSONResponse:
        model = data["model"]
        if request.scope.get("batch_job") and (
            not run
            or not run.batch
            or decision
            or not self.batch_supported(member, model, data)
        ):
            return failure(400, "batch_unsupported")
        flags = self.cfg.features.get(member, self.default_policy).effective(model)
        if request.scope.get("embedding_request"):
            return flags
        native = request.scope.get("native_request")
        if (
            native
            and not flags["reasoning_effort"]
            and (
                native.body.get("reasoning")
                or native.body.get("thinking", {}).get("type")
                in ("enabled", "adaptive")
            )
        ):
            return failure(403, "reasoning_effort_disabled")
        if denied := denied_feature(data, flags):
            return failure(403, denied)
        if unsupported := self.support_for(member, model).unsupported(
            data,
            policy.budget if policy is not None else None,
            max_tokens=project.max_tokens,
            dimensions=request.scope.get("image_dimensions", ()),
        ):
            return failure(400, unsupported)
        return flags

    async def prepare(
        self,
        call: ProviderCall,
        source_name: str,
        member: str,
        original: Payload,
        project: "Project",
        decision: bool,
        *,
        embedding: Payload | None = None,
        audio_upload: tuple[str, bytes, str] | None = None,
    ) -> PreparedHTTP | tuple[Payload, Payload] | Response:
        run = call.run
        if run and not run.alias:
            run.report["attempts"][-1]["subscription"] = (
                source_name == "codex" and self.cfg.accounts[member].auth == "chatgpt"
            )
        if source_name == "codex":
            if self.pool is None:
                return failure(503, "codex_unavailable")
            call.quota_caps = self.cfg.accounts[member].quota_caps
            if call.quota_caps and (
                delay := await self.pool.budget_delay(member, call.quota_caps)
            ):
                return failure(429, "subscription_quota_limit", delay)
            return await call.prepare_codex(original, self.pool, member)
        if (
            embedding is not None
            or "_speech" in original
            or "_rerank" in original
            or "_moderation" in original
            or audio_upload is not None
        ):
            return await self._prepare_specialist(
                call, source_name, original, embedding, audio_upload
            )
        return await self.prepare_http(
            source_name,
            original,
            project.max_tokens,
            decision=decision,
            delivery=call.delivery,
            native=call.passthrough,
        )

    async def _prepare_specialist(
        self,
        call: ProviderCall,
        source_name: str,
        original: Payload,
        embedding: Payload | None,
        audio_upload: tuple[str, bytes, str] | None,
    ) -> PreparedHTTP | JSONResponse:
        _, headers, tls, _ = self.bindings[source_name]
        provider = self.cfg.providers[source_name]
        adapter = catalog_adapter(provider)
        protocol: Literal[
            "transcription", "rerank", "moderation", "embeddings", "speech"
        ]
        if audio_upload is not None:
            protocol = "transcription"
            call.transcription_adapter = adapter
            call.audio_upload = audio_upload
            call.transcription_format = original["_transcription"]
            build_audio = (
                adapter.translation_request
                if original.get("_translation")
                else adapter.transcription_request
            )
            url, translated = build_audio(
                provider,
                {
                    key: original[key]
                    for key in ("model", "language")
                    if key in original
                },
            )
        elif "_rerank" in original:
            protocol = "rerank"
            url = provider.base_url.rstrip("/") + "/rerank"
            translated = rerank.outbound(original)
            call.return_documents = original["_rerank"]["return_documents"]
        elif "_moderation" in original:
            protocol = "moderation"
            url = provider.base_url.rstrip("/") + "/moderations"
            translated = moderation.outbound(original)
        elif embedding is not None:
            protocol = "embeddings"
            body = {**embedding, "model": original["model"]}
            call.embedding = EmbeddingExchange(adapter, body)
            url, translated = adapter.embedding_request(provider, body)
        else:
            protocol = "speech"
            call.speech_adapter = adapter
            url, translated = adapter.speech_request(
                provider, speech.outbound(original)
            )
        support = Capabilities(protocol=protocol)
        resolved = await self.authorize_http(headers, support)
        if isinstance(resolved, JSONResponse):
            return resolved
        if protocol == "speech":
            resolved = adapter.speech_headers(provider, resolved)
        return PreparedHTTP(
            url=url,
            headers=resolved,
            tls=tls,
            support=support,
            data=translated,
            include_usage=False,
            token_field="",
            translated=None,
        )

    def reserve_source(
        self, member: str, admission: "Admission", stack: "AsyncExitStack"
    ) -> str | None:
        if member in self.cfg.accounts:
            return "codex"
        if admission.providers[member] >= self.cfg.providers[member].concurrency:
            return None
        admission.reserve(stack, admission.providers, member)
        return member

    async def _admit_prepared(
        self,
        call: ProviderCall,
        request: "Request",
        project: "Project",
        source_name: str,
        member: str,
        original: Payload,
        prepared: PreparedHTTP | tuple[Payload, Payload],
        *,
        decision: bool,
        external_search: bool,
    ) -> tuple[Payload, dict[str, str] | None] | JSONResponse:
        run = call.run
        http = prepared if isinstance(prepared, PreparedHTTP) else None
        counter = None
        if (
            http
            and call.meter
            and not decision
            and not external_search
            and not (run and run.batch)
            and counting.supported(
                self.cfg.providers[member], http.support.protocol, original
            )
        ):
            counter = partial(
                counting.count_input,
                http,
                provider=self.cfg.providers[member],
                transport=self.transport,
            )
        return await self.calls.admit_call(
            call,
            request.scope,
            project,
            source_name,
            original,
            decision,
            http.data if http else original,
            protocol=http.support.protocol if http else "codex",
            headers=http.headers if http else None,
            counter=counter,
        )

    def _provider_call(
        self,
        request: "Request",
        member: str,
        data: Payload,
        meter: "Meter | None",
        run: "Execution | None",
        stack: "AsyncExitStack",
        blocked_image: str | None,
    ) -> ProviderCall:
        native = request.scope.get("native_request")
        if native and run and run.alias:
            native = native.for_attempt(self.cfg.providers.get(member), data)
        return ProviderCall(
            data["model"],
            None if native and native.count_only else meter,
            run,
            stack,
            request.scope.get("delivery"),
            blocked_image=blocked_image,
            native=native,
        )

    async def execute(
        self,
        request: "Request",
        project: "Project",
        policy: "Policy | None",
        admission: "Admission",
        data: "dict[str, Any]",
        member: str,
        stack: "AsyncExitStack",
        *,
        decision: bool = False,
        run: "Execution | None" = None,
    ) -> "Response":
        flags = self.validate(request, project, policy, data, member, decision, run)
        if isinstance(flags, Response):
            return flags
        image_blocks = image_output_blocks(
            member, data, flags, decision=decision, alias=run.alias if run else None
        )
        meter = run.meter if run else request.scope.get("token_meter")
        source_name = self.reserve_source(member, admission, stack)
        if source_name is None:
            return failure(429, "provider_busy")
        call = self._provider_call(
            request, member, data, meter, run, stack, image_blocks.get(source_name)
        )
        # Only translate a copy. Policies, pricing and output measurement must
        # see the original chat fields, even for Responses-based providers.
        original = data
        external_search = searxng.requested(data)
        if external_search and (
            not request.scope.get("search_query")
            or data["messages"][-1]["role"] != "user"
        ):
            return failure(400, "search_query_required")

        prepared = await self.prepare(
            call,
            source_name,
            member,
            original,
            project,
            decision,
            embedding=request.scope.get("embedding_body"),
            audio_upload=request.scope.get("audio_upload"),
        )
        if isinstance(prepared, Response):
            return prepared
        admitted = await self._admit_prepared(
            call,
            request,
            project,
            source_name,
            member,
            original,
            prepared,
            decision=decision,
            external_search=external_search,
        )
        if isinstance(admitted, Response):
            return admitted
        data, outgoing_headers = admitted
        if external_search:
            suffix = await _retrieve_search(request.scope, run, meter)
            if not isinstance(suffix, str):
                return suffix
            data = searxng.augment(data, suffix)
        if not isinstance(prepared, PreparedHTTP):
            return await call.codex(
                data,
                self.pool,
                member,
                None if external_search else prepared,
                image_blocks,
            )
        outgoing_headers = require_headers(outgoing_headers)
        return await call.http(
            prepared.payload(data, external_search=external_search),
            url=prepared.url,
            headers=outgoing_headers,
            tls=prepared.tls,
            source_name=source_name,
            provider=self.cfg.providers[source_name],
            support=prepared.support,
            sockets=request.scope.get("connections"),
            transport=self.transport,
            decision=decision,
            include_usage=prepared.include_usage,
            policy=policy,
        )
