"""Build private, versioned cache partitions before request fields are consumed."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from inference import affinity
from starlette.datastructures import Headers

if TYPE_CHECKING:
    from inference.execution import Execution
    from inference.routing import Candidate

    from .config import Connection, Snapshot
    from .policy import Effective


@dataclass(frozen=True, slots=True)
class Options:
    bypass: bool
    refresh: bool
    ttl: int | None
    prompt_bypass: bool
    session: str | None


def directives(headers: Headers, playground_bypass: bool = False) -> Options:
    def single(name: str, allowed: set[str] | None = None) -> str | None:
        values = headers.getlist(name)
        if not values:
            return None
        value = values[0].lower()
        if len(values) > 1 or (allowed and value not in allowed):
            raise HTTPException(400, "invalid_cache_directive")
        return value

    directive = single("x-ai-cache", {"bypass", "refresh"})
    ttl = single("x-ai-cache-ttl")
    if ttl is not None and (
        not re.fullmatch(r"(?a)\d{1,5}", ttl) or not 1 <= int(ttl) <= 86400
    ):
        raise HTTPException(400, "invalid_cache_ttl")
    controls = {
        part.split("=", 1)[0].strip().lower()
        for value in headers.getlist("cache-control")
        for part in value.split(",")
    }
    return Options(
        playground_bypass
        or directive == "bypass"
        or bool(controls & {"no-cache", "no-store"}),
        directive == "refresh",
        int(ttl) if ttl else None,
        bool(single("x-ai-prompt-cache", {"bypass"})),
        affinity.session(headers),
    )


def _text(content: object) -> bool:
    # The validated user message can contain ordered text parts. Keep them
    # intact in the fingerprint, before normalization or attachment extraction.
    return isinstance(content, str) or (
        isinstance(content, list)
        and bool(content)
        and all(
            isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
            and set(part) == {"type", "text"}
            for part in content
        )
    )


def text_only(data: dict[str, Any]) -> bool:
    return (
        not data.keys()
        & {"web_search_options", "output_file", "image", "video", "audio", "tools"}
        and data.get("modalities", ["text"]) == ["text"]
        and all(_text(message["content"]) for message in data.get("messages", ()))
    )


def _normalized(value: object) -> object:
    if isinstance(value, list):
        return [_normalized(v) for v in value]
    if isinstance(value, dict):
        # The schema controls the visible order of generated properties.
        return {
            k: (
                value[k]
                if k in ("schema", "validation_schema")
                else _normalized(value[k])
            )
            for k in sorted(value)
        }
    return value


def digest(secret: str, label: str, *parts: object) -> str:
    raw = json.dumps(
        [1, label, *parts], ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    return hmac.digest(secret.encode(), raw.encode(), "sha256").hex()


def fingerprint(data: dict[str, Any]) -> str:
    raw = json.dumps(
        _normalized(data), ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def lookup_key(
    run: Execution,
    options: Options,
    snapshot: Snapshot,
    connection: Connection,
    effective: Effective,
    catalog_revision: str | None,
    body: str,
) -> str:
    meter = run.meter
    return digest(
        meter.digest,
        "response",
        meter.owner,
        meter.identifier,
        meter.project,
        meter.policy,
        snapshot.version,
        (
            snapshot.workspace.default_epoch
            if not (run.alias and run.alias.cache.response.connection_id)
            else None
        ),
        catalog_revision,
        run.source,
        "/v1/chat/completions",
        run.report["requested"],
        run.task,
        run.report.get("variant"),
        run.chat_id or options.session,
        run.pinned,
        connection.driver,
        asdict(effective),
        options.ttl,
        options.prompt_bypass,
        body,
    )


def binding(
    run: Execution,
    key: str,
    choice: Candidate,
    destination: tuple[str | None, str],
    effective: Effective,
    data: dict[str, Any],
) -> str:
    return digest(
        run.meter.digest,
        "binding",
        key,
        choice.alias_path,
        choice.positions,
        choice.connection,
        destination,
        choice.model,
        choice.reasoning_effort,
        asdict(effective),
        fingerprint(data),
    )
