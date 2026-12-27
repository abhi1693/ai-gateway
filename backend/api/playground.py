"""Session-bound Playground requests go through the same ASGI gateway as clients."""

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any, Literal

from api.errors import error_response
from api.workspace_inference import WorkspaceInference, workspace_credential
from concurrency.async_work import complete, compute, decode
from config.settings import Strict
from cryptography.fernet import InvalidToken
from fastapi import FastAPI, HTTPException, Query, Request, Response, params
from jobs.job_submission import PRIVATE
from media import content_files
from protocols import chat_protocol
from protocols.router_json import render
from providers import ImageProfile
from pydantic import Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession
from starlette.datastructures import Headers
from starlette.types import Message, Receive, Scope, Send
from storage import playground_store as store

if TYPE_CHECKING:
    from identity.auth import SessionDependency
    from inference.service import ResolvedToken, Router

SSE_DATA_PREFIX = b"data: "

CHAT = "/v1/chat/completions"
ROOT = "/api/workspace/playground"
LIMIT = 32 * 1024**2


class TargetVariant(ImageProfile):
    input_modalities: list[str] | None
    output_modalities: list[str] | None
    video_aspect_ratios: list[str]
    video_durations: list[int]
    video_backend: Literal["openai_hosted", "openrouter"] | None
    audio_formats: list[str]
    web_search: bool
    search_providers: list[str] = Field(default_factory=list)
    require_search_query: bool = False
    automatic_search: bool = False
    parameters: list[str]
    reasoning_efforts: list[str] | None


class PlaygroundTarget(Strict):
    id: str
    is_alias: bool
    owned_by: str


class TargetCapabilities(Strict):
    is_alias: bool
    max_files: int = content_files.MAX_FILES
    max_file_bytes: int = content_files.BYTES_LIMIT
    image_formats: list[str] = Field(
        default_factory=lambda: list(content_files.IMAGE_TYPES)
    )
    variants: list[TargetVariant]
    max_output_tokens: int


class SpeechVariant(Strict):
    voices: list[str]
    audio_formats: list[Literal["mp3", "wav"]]
    supported_parameters: list[str]
    speed_range: list[float] | None = None


class SpeechInput(Strict):
    model: str
    input: str
    voice: str
    response_format: Literal["mp3", "wav"]
    speed: float | None = None
    instructions: str | None = None


class SendSpeech(Strict):
    token_id: str = Field(min_length=1, max_length=80)
    revision: int
    turn_id: store.Identifier
    request: SpeechInput


class Completion:
    """Fold the gateway's normalized SSE frames into an inspectable completion."""

    def __init__(self) -> None:
        self.info: dict[str, Any] = {}
        self.choices: dict[int, dict[str, Any]] = {}
        self.size = 0
        self.done = False
        self.error: dict[str, Any] | None = None

    async def event(self, raw: bytes) -> bool:
        if raw == b"data: [DONE]\n\n":
            self.done = True
            return False
        self.size += len(raw)
        if self.size > LIMIT:
            raise OverflowError
        chunk = await decode(raw.removeprefix(SSE_DATA_PREFIX))
        if "error" in chunk:
            self.error = chunk["error"]
            return False
        for key, value in chunk.items():
            if key not in ("choices", "object"):
                self.info[key] = value
        token = False
        for choice in chunk["choices"]:
            token |= self._record_choice(choice)
        return token

    def _record_choice(self, choice: dict[str, Any]) -> bool:
        token = False
        index = choice["index"]
        current = self.choices.setdefault(
            index,
            {
                "index": index,
                "message": {"role": "assistant"},
                "finish_reason": None,
            },
        )
        for key, value in choice["delta"].items():
            if key in ("content", "refusal") and isinstance(value, str):
                current["message"].setdefault(key, []).append(value)
                token |= bool(value)
            elif key in ("images", "annotations") and isinstance(value, list):
                current["message"].setdefault(key, []).extend(value)
        if choice.get("finish_reason") is not None:
            current["finish_reason"] = choice["finish_reason"]
        return token

    def result(self) -> dict[str, Any]:
        for choice in self.choices.values():
            for key in ("content", "refusal"):
                if parts := choice["message"].get(key):
                    choice["message"][key] = "".join(parts)
        return {
            **self.info,
            "object": "chat.completion",
            "choices": list(self.choices.values()),
            **({"error": self.error} if self.error else {}),
        }


class ResponseEvents:
    """Keep the terminal Responses envelope and forward text deltas as they arrive."""

    done = False
    error: dict[str, Any] | None = None
    response: dict[str, Any] | None = None

    async def event(self, raw: bytes) -> bool:
        if len(raw) > LIMIT:
            raise OverflowError
        event = await decode(raw.split(SSE_DATA_PREFIX, 1)[-1])
        kind = event.get("type")
        if kind in ("response.completed", "response.incomplete"):
            self.response = event["response"]
            self.done = True
        elif kind in ("error", "response.failed"):
            self.error = (
                event.get("response", {}).get("error")
                or event.get("error")
                or {"message": event.get("message", "Response failed.")}
            )
        return kind in ("response.output_text.delta", "response.refusal.delta")

    def result(self) -> dict[str, Any] | None:
        return {"error": self.error} if self.error else self.response


def turn_status(response: dict[str, Any]) -> store.Status:
    statuses: dict[str, store.Status] = {
        "queued": "running",
        "in_progress": "running",
        "cancelled": "cancelled",
        "failed": "failed",
    }
    return statuses.get(response.get("status", ""), "completed")


def wire_request(data: dict[str, Any]) -> bytes:
    raw = render(data)
    # Bound and validate before persisting arbitrary JSON or allocating message rows.
    if "input" in data:
        if (
            data.keys()
            - {
                "model",
                "input",
                "stream",
                "background",
                "reasoning",
                "text",
                "temperature",
                "top_p",
                "max_output_tokens",
            }
            or not isinstance(data["input"], list)
            or not data["input"]
            or any(
                not isinstance(m, dict)
                or set(m) != {"role", "content"}
                or not isinstance(m["content"], str)
                for m in data["input"]
            )
        ):
            raise ValueError
        if type(data.get("background", False)) is not bool or (
            data.get("background") and data.get("stream")
        ):
            raise ValueError
        chat_protocol._native_payload(
            {k: v for k, v in data.items() if k != "background"},
            "responses",
            None,
            None,
            len(raw),
            None,
        )
    else:
        chat_protocol.parse(raw)
    return raw


@dataclass(slots=True)
class DeliveryState:
    """Record the gateway output, then send the terminal response after persistence."""

    chat: str
    turn_id: str
    recorder: ResponseEvents | Completion
    started: float = field(default_factory=time.monotonic)
    raw: bytearray = field(default_factory=bytearray)
    status: store.Status = "interrupted"
    response: dict[str, Any] | None = None
    header: Message | None = None
    streamed: bool = False
    first_token_ms: int | None = None
    trace_id: str | None = None

    def _begin(self, message: Message) -> Message:
        values = Headers(raw=message["headers"])
        self.trace_id = values.get("x-ai-trace-id")
        self.streamed = "text/event-stream" in values.get("content-type", "")
        self.header = {
            **message,
            "headers": [
                (k, v)
                for k, v in message["headers"]
                if k.lower() not in {b"content-length", b"cache-control"}
            ]
            + [
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
                (b"x-playground-chat", self.chat.encode()),
                (b"x-playground-turn", self.turn_id.encode()),
            ],
        }
        return self.header

    async def forward(
        self, message: Message, scope: Scope, child: Scope, send: Send
    ) -> None:
        if message["type"] == "http.response.start":
            header = self._begin(message)
            if child.get("execution"):
                scope["execution"] = child["execution"]
            if self.streamed:
                await send(header)
            return
        part = message.get("body", b"")
        if not part:
            return
        if not self.streamed:
            if len(self.raw) + len(part) > LIMIT:
                raise OverflowError
            self.raw.extend(part)
            return
        if await self.recorder.event(part) and self.first_token_ms is None:
            self.first_token_ms = round((time.monotonic() - self.started) * 1000)
        if not self.recorder.done and not self.recorder.error:
            await send({**message, "more_body": True})

    async def resolve(self) -> None:
        if self.streamed:
            if self.recorder.error:
                self.status = "failed"
            else:
                self.status = "completed" if self.recorder.done else "cancelled"
            return
        if not self.header:
            return
        response = await decode(self.raw)
        self.response = response
        if self.header["status"] == 200:
            self.status = (
                turn_status(response)
                if isinstance(self.recorder, ResponseEvents)
                else "completed"
            )
        else:
            self.status = "cancelled" if self.header["status"] == 499 else "failed"

    def invalid_response(self) -> None:
        self.status = "failed"
        self.recorder.error = {
            "code": "invalid_response",
            "message": "Invalid or oversized response.",
        }
        self.response = {"error": self.recorder.error}
        if not self.streamed:
            self.header = None

    async def flush(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.streamed:
            if self.recorder.error:
                end = SSE_DATA_PREFIX + render({"error": self.recorder.error}) + b"\n\n"
            elif self.recorder.done:
                end = b"data: [DONE]\n\n"
            else:
                end = b""
            await send({"type": "http.response.body", "body": end})
        elif self.header:
            # The browser reads the committed turn (including metadata) after
            # delivery. Avoid transferring a large generated file a second time.
            if (
                self.header["status"] == 200
                and Headers(scope=scope).get("prefer") == "return=minimal"
            ):
                self.header["headers"].append(
                    (b"preference-applied", b"return=minimal")
                )
                payload = render({"chat_id": self.chat, "turn_id": self.turn_id})
            else:
                payload = bytes(self.raw)
            await send(self.header)
            await send({"type": "http.response.body", "body": payload})
        else:
            await chat_protocol.failure(502, "invalid_response")(scope, receive, send)


class GatewayResponse(Response):
    """Forward SSE immediately, preserving disconnects and committing before DONE."""

    def __init__(
        self,
        engine: AsyncEngine,
        router: "Router",
        credential: "ResolvedToken",
        body: store.SendChat,
        wire: bytes,
        author: str | None = None,
    ) -> None:
        super().__init__()
        self.author = author
        self.engine, self.router, self.credential = engine, router, credential
        self.body_model, self.wire = body, wire

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        child: Scope = {}
        committed = False
        try:
            committed = await self.deliver(scope, receive, send, child)
        finally:
            if flow := child.get("reuse"):
                await flow.finish(committed)

    def _request(self, scope: Scope, receive: Receive, child: Scope) -> Receive:
        body = self.body_model
        responses = "input" in body.request
        if responses:
            path = "/v1/responses"
        else:
            path = CHAT + "/validate" if body.validate_only else CHAT
        headers = [(b"content-type", b"application/json"), (b"host", b"internal")]
        if not body.validate_only:
            headers.append(
                (b"idempotency-key", ("playground-" + body.turn_id).encode())
            )
        # Never forward browser headers, credentials, cookies or URL parameters.
        child.update(
            {
                "type": "http",
                "asgi": scope.get("asgi", {"version": "3.0"}),
                "http_version": "1.1",
                "method": "POST",
                "path": path,
                "raw_path": path.encode(),
                "scheme": "http",
                "query_string": b"",
                "root_path": "",
                "headers": headers,
                "timeline": scope["timeline"],
                "playground_search": True,
                "bypass_response_cache": body.bypass_response_cache,
            }
        )
        sent_request = False

        async def read() -> Message:
            nonlocal sent_request
            if not sent_request:
                sent_request = True
                return {"type": "http.request", "body": self.wire, "more_body": False}
            return await receive()

        return read

    async def _save(self, delivery: DeliveryState, owner: str, request_id: str) -> bool:
        if delivery.streamed:
            delivery.response = await compute(delivery.recorder.result)
        try:
            return await complete(
                store.finish(
                    self.engine,
                    owner,
                    delivery.chat,
                    self.body_model,
                    request_id,
                    delivery.response,
                    status=delivery.status,
                    http_status=delivery.header["status"] if delivery.header else None,
                    duration_ms=(
                        None
                        if delivery.status == "running"
                        else round((time.monotonic() - delivery.started) * 1000)
                    ),
                    first_token_ms=delivery.first_token_ms,
                    trace_id=delivery.trace_id,
                )
            )
        except SQLAlchemyError:
            if not delivery.streamed:
                raise
            delivery.recorder.error = {
                "code": "history_unavailable",
                "message": "Could not save this answer. Check usage before retrying.",
            }
            return False

    async def deliver(
        self, scope: Scope, receive: Receive, send: Send, child: Scope
    ) -> bool:
        body = self.body_model
        token, workspace = self.credential
        owner = workspace.id
        read = self._request(scope, receive, child)
        if body.validate_only:
            await self.router.dispatch(child, read, send, token, workspace)
            return False

        request_id = scope["timeline"].id
        chat, number = await store.start(
            self.engine, owner, body, request_id, author=self.author
        )
        child.update(
            playground_chat=chat,
            playground_turn=body.turn_id,
            playground_number=number,
            playground_author=self.author,
        )
        recorder = ResponseEvents() if "input" in body.request else Completion()
        delivery = DeliveryState(chat, body.turn_id, recorder)

        async def forward(message: Message) -> None:
            await delivery.forward(message, scope, child, send)

        try:
            await self.router.dispatch(child, read, forward, token, workspace)
            await delivery.resolve()
        except (OSError, asyncio.CancelledError):
            delivery.status = "cancelled"
            raise
        except (ValueError, OverflowError, RecursionError):
            delivery.invalid_response()
        finally:
            saved = await self._save(delivery, owner, request_id)
        await delivery.flush(scope, receive, send)
        return saved and delivery.status == "completed" and not recorder.error


@dataclass(frozen=True, slots=True)
class _Conversation:
    engine: AsyncEngine
    router: "Router | None"
    user: dict[str, Any]

    async def read(
        self,
        chat_id: str,
        number: int | None = None,
        *,
        cancel_turn: str | None = None,
    ) -> bytes:
        try:
            return await store.detail(
                self.engine,
                self.user["owner"],
                chat_id,
                number,
                author=self.user["member"],
                refresh=lambda turn, response: self.background(
                    turn, response, cancel_turn
                ),
            )
        except InvalidToken:
            raise HTTPException(
                503, "Conversation is unavailable.", headers=PRIVATE
            ) from None

    async def background(
        self,
        turn: store.Turn,
        response: dict[str, Any],
        cancel_turn: str | None = None,
    ) -> dict[str, Any]:
        if cancel_turn and turn.id != cancel_turn:
            raise HTTPException(409, "This turn is no longer active.")
        status, result = await WorkspaceInference(
            self.engine, self.router, self.user, turn.token_id
        ).background(
            background_id=response["id"],
            cancel=bool(cancel_turn),
        )
        if status >= 500 or status == 429:
            raise HTTPException(503, "Could not refresh the background response.")
        turn.status = turn_status(result) if status == 200 else "failed"
        if turn.status != "running":
            turn.duration_ms = await store.job_duration(
                self.engine, self.user["owner"], turn.token_id, response["id"]
            )
            turn.http_status = status
            await store.finish(
                self.engine,
                self.user["owner"],
                turn.chat,
                turn,
                turn.request_id,
                result,
                status=turn.status,
                http_status=status,
                duration_ms=turn.duration_ms,
            )
        return result


def _install_history(
    api: FastAPI,
    session: params.Depends,
    engine: AsyncEngine,
    router: "Router | None",
    require: "SessionDependency",
) -> None:
    @api.get(
        ROOT + "/chats",
        operation_id="listPlaygroundChats",
        responses={503: error_response("Chat history is unavailable.")},
    )
    async def listing(
        response: Response,
        user: Annotated[dict[str, Any], session],
        offset: int = Query(0, ge=0),
        limit: int = Query(40, ge=1, le=100),
    ) -> store.ChatHistory:
        response.headers.update(PRIVATE)
        try:
            return await store.history(
                engine, user["owner"], offset, limit, author=user["member"]
            )
        except InvalidToken:
            raise HTTPException(
                503, "Chat history is unavailable.", headers=PRIVATE
            ) from None

    missing = error_response("Conversation or turn not found.")
    unavailable = error_response("The conversation is unavailable.")

    @api.post(
        ROOT + "/chats/{chat_id}/turns/{turn_id}/cancel",
        operation_id="cancelPlaygroundTurn",
        status_code=204,
        responses={
            404: missing,
            503: unavailable,
            409: error_response("This turn is no longer active."),
        },
    )
    async def cancel(
        chat_id: store.Identifier,
        turn_id: store.Identifier,
        user: Annotated[dict[str, Any], session],
    ) -> None:
        await _Conversation(engine, router, user).read(chat_id, cancel_turn=turn_id)

    @api.get(
        ROOT + "/chats/{chat_id}",
        operation_id="getPlaygroundChat",
        response_model=store.ChatDetail,
        responses={404: missing, 503: unavailable},
    )
    async def detail(
        request: Request,
        chat_id: store.Identifier,
        number: int | None = Query(None, ge=1),
        *,
        user: Annotated[dict[str, Any], session],
    ) -> Response:
        data = await _Conversation(engine, router, user).read(chat_id, number)
        # Check the current browser binding and concurrent deletion after decryption.
        current = await require(request)
        async with AsyncSession(engine) as s:
            await store.get_chat(s, current["owner"], chat_id, author=current["member"])
        return Response(data, media_type="application/json", headers=PRIVATE)

    @api.patch(
        ROOT + "/chats/{chat_id}",
        operation_id="renamePlaygroundChat",
        status_code=204,
        max_body_size=2048,
    )
    async def rename(
        chat_id: store.Identifier,
        body: store.RenameChat,
        user: Annotated[dict[str, Any], session],
    ) -> None:
        await store.rename(
            engine, user["owner"], chat_id, body.title, author=user["member"]
        )

    @api.delete(
        ROOT + "/chats/{chat_id}", operation_id="deletePlaygroundChat", status_code=204
    )
    async def erase(
        chat_id: store.Identifier, user: Annotated[dict[str, Any], session]
    ) -> None:
        await store.remove(engine, user["owner"], chat_id, author=user["member"])
        if router:
            await router.cache.purge(user["owner"], "chat", chat_id)


def install(
    api: FastAPI,
    session: params.Depends,
    engine: AsyncEngine,
    router: "Router | None",
    require: "SessionDependency",
) -> None:
    @api.get(
        ROOT + "/targets",
        operation_id="listPlaygroundTargets",
    )
    async def targets(
        response: Response,
        revision: int,
        token_id: str = Query(min_length=1, max_length=80),
        video: bool = False,
        image: bool = False,
        speech: bool = False,
        transcription: bool = False,
        source: str | None = Query(None, pattern=r"^[a-zA-Z0-9_-]{1,48}$"),
        *,
        user: Annotated[dict[str, Any], session],
    ) -> list[PlaygroundTarget]:
        response.headers.update(PRIVATE)
        data = await WorkspaceInference(engine, router, user, token_id).targets(
            revision,
            video=video,
            image=image,
            speech=speech,
            transcription=transcription,
            source=source,
        )
        return sorted(
            (
                PlaygroundTarget(
                    id=item["id"], is_alias=item["is_alias"], owned_by=item["owned_by"]
                )
                for item in data["data"]
            ),
            key=lambda item: (not item.is_alias, item.id.casefold()),
        )

    @api.get(
        ROOT + "/speech/capabilities",
        operation_id="getPlaygroundSpeechCapabilities",
        response_model=list[SpeechVariant],
    )
    async def speech_capabilities(
        response: Response,
        revision: int,
        token_id: str = Query(min_length=1, max_length=80),
        target: str = Query(min_length=1, max_length=512),
        *,
        user: Annotated[dict[str, Any], session],
    ) -> list[dict[str, Any]]:
        response.headers.update(PRIVATE)
        data = await WorkspaceInference(engine, router, user, token_id).capabilities(
            revision, speech=True, target=target
        )
        return [
            {k: v for k, v in item.items() if k in SpeechVariant.model_fields}
            for item in data["capabilities"]
        ]

    @api.post(
        ROOT + "/transcriptions",
        operation_id="sendPlaygroundTranscription",
        response_model=dict[str, str],
        max_body_size=content_files.WIRE_LIMIT,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "multipart/form-data": {
                        "schema": {
                            "type": "object",
                            "required": ["model", "file"],
                            "properties": {
                                "file": {"type": "string", "format": "binary"},
                                "model": {"type": "string"},
                                "language": {"type": "string"},
                            },
                        }
                    }
                },
            }
        },
    )
    async def transcribe(
        request: Request,
        revision: int,
        turn_id: store.Identifier,
        token_id: str = Query(min_length=1, max_length=80),
        *,
        user: Annotated[dict[str, Any], session],
    ) -> Response:
        return await WorkspaceInference(engine, router, user, token_id).transcribe(
            revision,
            idempotency_key=turn_id,
            upload=request,
        )

    @api.post(
        ROOT + "/speech",
        operation_id="sendPlaygroundSpeech",
        response_class=Response,
        responses={
            200: {
                "content": {
                    mime: {"schema": {"type": "string", "format": "binary"}}
                    for mime in ("audio/mpeg", "audio/wav")
                }
            }
        },
        max_body_size=content_files.TEXT_LIMIT + 4096,
    )
    async def synthesize(
        body: SendSpeech, user: Annotated[dict[str, Any], session]
    ) -> Response:
        return await WorkspaceInference(engine, router, user, body.token_id).synthesize(
            body.revision,
            idempotency_key=body.turn_id,
            speech_body=body.request.model_dump(exclude_none=True),
        )

    @api.get(
        ROOT + "/capabilities",
        operation_id="getPlaygroundCapabilities",
    )
    async def capabilities(
        response: Response,
        revision: int,
        token_id: str = Query(min_length=1, max_length=80),
        target: str = Query(min_length=1, max_length=320),
        *,
        user: Annotated[dict[str, Any], session],
    ) -> TargetCapabilities:
        response.headers.update(PRIVATE)
        data = await WorkspaceInference(engine, router, user, token_id).capabilities(
            revision, target=target
        )
        project_limit = data["project_max_tokens"]
        alias_limit = data.get("policy", {}).get("limits", {}).get("output_tokens")
        return TargetCapabilities(
            is_alias=data["is_alias"],
            max_output_tokens=min(project_limit, alias_limit or project_limit),
            variants=[
                TargetVariant(
                    **{k: v[k] for k in ImageProfile.model_fields},
                    input_modalities=v["input_modalities"],
                    output_modalities=v["output_modalities"],
                    video_aspect_ratios=v["video_aspect_ratios"],
                    video_durations=v["video_durations"],
                    video_backend=v["video_backend"],
                    audio_formats=v["audio_formats"],
                    web_search="web_search_options" in v["parameters"],
                    search_providers=v.get("search_providers", []),
                    require_search_query=v.get("require_search_query", False),
                    automatic_search=v.get("automatic_search", False),
                    parameters=v["parameters"],
                    reasoning_efforts=v["reasoning_efforts"],
                )
                for v in data["variants"]
            ],
        )

    @api.post(
        ROOT + "/chat",
        operation_id="sendPlaygroundChat",
        response_model=dict,
        responses={
            200: {"content": {"text/event-stream": {}}},
            503: error_response("Inference is unavailable."),
        },
        max_body_size=content_files.WIRE_LIMIT + 4096,
    )
    async def submit(
        body: store.SendChat, user: Annotated[dict[str, Any], session]
    ) -> Response:
        if router is None:
            raise HTTPException(503, "Inference unavailable")
        credential = await workspace_credential(
            engine, user, body.token_id, body.revision
        )
        if body.validate_only and "input" in body.request:
            return chat_protocol.failure(400, "unsupported_response_options")
        try:
            wire = await compute(wire_request, body.request)
        except OverflowError:
            return chat_protocol.failure(413, "request_too_large")
        except content_files.FileProblem as exc:
            return chat_protocol.failure(400, content_files.problem_code(exc))
        except HTTPException as exc:
            return chat_protocol.failure(exc.status_code, exc.detail)
        except (TypeError, ValueError, RecursionError, AttributeError, KeyError):
            return chat_protocol.failure(400, "invalid_request")
        return GatewayResponse(
            engine, router, credential, body, wire, author=user["member"]
        )

    _install_history(api, session, engine, router, require)
