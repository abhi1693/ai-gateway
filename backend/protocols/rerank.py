"""Text reranking with original document indices and gateway-controlled echoes."""

import json
import math
import uuid
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, TypeGuard

from media import content_files
from protocols.contracts import unique_object

if TYPE_CHECKING:
    from models.discovery import RequestProfile
    from providers.upstream import ProviderCall

PATH = "/v1/rerank"
PARAMETERS = ("model", "query", "documents", "top_n", "return_documents")
MAX_DOCUMENTS = 1000


class RankedDocument(TypedDict):
    index: int
    relevance_score: float
    document: NotRequired[dict[str, str]]


def text(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip())


def parse(raw: bytes | bytearray | str) -> dict[str, Any]:
    if len(raw) > content_files.TEXT_LIMIT:
        raise OverflowError
    body = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(body, dict) or body.keys() - set(PARAMETERS):
        raise content_files.FileProblem("invalid_rerank")
    model, query, documents = (
        body.get("model"),
        body.get("query"),
        body.get("documents"),
    )
    if (
        not text(model)
        or len(model) > 512
        or not model.isprintable()
        or not text(query)
        or not isinstance(documents, list)
        or not 1 <= len(documents) <= MAX_DOCUMENTS
        or not all(map(text, documents))
    ):
        raise content_files.FileProblem("invalid_rerank")
    limit = body.get("top_n", len(documents))
    echo = body.get("return_documents", False)
    if (
        type(limit) is not int
        or not 1 <= limit <= len(documents)
        or type(echo) is not bool
    ):
        raise content_files.FileProblem("invalid_rerank_options")
    return {
        "model": model,
        "messages": [{"role": "user", "content": item} for item in [query, *documents]],
        "_rerank": {"top_n": limit, "return_documents": echo},
    }


def outbound(data: dict[str, Any]) -> dict[str, Any]:
    query, *documents = data["messages"]
    return {
        "model": data["model"],
        "query": query["content"],
        "documents": [d["content"] for d in documents],
        "top_n": data["_rerank"]["top_n"],
    }


def normalize(
    body: dict[str, Any], data: dict[str, Any], call: "ProviderCall"
) -> dict[str, Any]:
    docs = data["documents"]
    rows = body.get("results", body.get("data"))
    limit = data["top_n"]
    if not isinstance(rows, list) or not limit <= len(rows) <= len(docs):
        raise ValueError
    found = set()
    results: list[RankedDocument] = []
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError
        index, score = row.get("index"), row.get("relevance_score")
        if (
            type(index) is not int
            or not 0 <= index < len(docs)
            or index in found
            or not isinstance(score, (float, int))
            or isinstance(score, bool)
            or not math.isfinite(score)
        ):
            raise ValueError
        found.add(index)
        results.append({"index": index, "relevance_score": score})
    results.sort(key=lambda item: item["relevance_score"], reverse=True)
    results = results[:limit]
    if call.return_documents:
        for item in results:
            item["document"] = {"text": docs[item["index"]]}
    return {
        "id": "rerank-" + uuid.uuid4().hex,
        "model": call.public_model,
        "results": results,
    }


def profile() -> "RequestProfile":
    from models.discovery import RequestProfile

    return RequestProfile(
        PARAMETERS,
        (),
        False,
        False,
        (),
        (),
        ("text",),
        ("scores",),
        (),
        (),
        (),
        None,
        (),
    )
