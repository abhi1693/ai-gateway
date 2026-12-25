"""Map OpenAI Responses search events to gateway evidence and chat citations."""

from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from identity.token_policy import Meter


def _record_call(
    item: dict[str, Any], calls: dict[str, str], queries: list[str]
) -> None:
    if item.get("status") != "completed":
        return
    action = item.get("action") or {}
    kind = action.get("type", "search")
    identifier = item.get("id")
    if kind not in ("search", "open_page", "find_in_page"):
        return
    if not isinstance(identifier, str) or identifier in calls:
        return
    calls[identifier] = kind
    if kind != "search":
        return
    values = action.get("queries") or [action.get("query")]
    if not isinstance(values, list):
        return
    for query in values:
        if len(queries) >= 10:
            break
        if isinstance(query, str) and query:
            queries.append(query[:512])


def _source(note: dict[str, Any]) -> dict[str, str] | None:
    url = note.get("url")
    if not isinstance(url, str) or len(url) > 4096:
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None
        if parsed.username or parsed.password:
            return None
    except ValueError:
        return None
    title = note.get("title")
    return {
        "title": title[:256] if isinstance(title, str) else parsed.hostname,
        "url": url,
    }


def _citations(
    part: dict[str, Any], offset: int, sources: dict[str, dict[str, str]]
) -> list[dict[str, Any]]:
    annotations = []
    for note in part.get("annotations") or ():
        if note.get("type") != "url_citation":
            continue
        start, end = note.get("start_index"), note.get("end_index")
        if type(start) is not int or type(end) is not int:
            continue
        if not 0 <= start < end <= len(part["text"]):
            continue
        source = _source(note)
        if source is None:
            continue
        sources[source["url"]] = source
        annotations.append(
            {
                "type": "url_citation",
                "url_citation": {
                    **source,
                    "start_index": offset + start,
                    "end_index": offset + end,
                },
            }
        )
    return annotations


def _account(meter: "Meter", calls: dict[str, str], searches: set[str]) -> None:
    meter.operations.update(calls)
    meter.searches.update(searches)
    if meter.run:
        if searches:
            meter.call["search_provider"] = "openai"
        meter.run.operations += len(calls)
        meter.run.search_attempts += len(searches)
    if meter.pricing:
        meter.pricing.count("searches", len(searches))


def _attach_search_details(
    result: dict[str, Any],
    calls: dict[str, str],
    queries: list[str],
    sources: dict[str, dict[str, str]],
    meter: "Meter|None",
) -> None:
    searches = {key for key, value in calls.items() if value == "search"}
    if meter:
        _account(meter, calls, searches)
    result["web_search_calls"] = len(searches)
    if searches:
        result["web_search_provider"] = "openai"
        result["web_search_details"] = {"sources": list(sources.values())}
        if queries and (not meter or meter.include_search_query):
            result["web_search_details"]["query"] = " · ".join(queries)


def annotate(
    response: dict[str, Any], result: dict[str, Any], meter: "Meter|None"
) -> None:
    calls: dict[str, str] = {}
    queries: list[str] = []
    sources: dict[str, dict[str, str]] = {}
    annotations = []
    offset = 0
    for item in response["output"]:
        if item["type"] == "web_search_call":
            _record_call(item, calls, queries)
        elif item["type"] == "message":
            for part in item["content"]:
                if part["type"] == "output_text":
                    annotations.extend(_citations(part, offset, sources))
                    offset += len(part["text"])
    _attach_search_details(result, calls, queries, sources, meter)
    if annotations:
        result["choices"][0]["message"]["annotations"] = annotations
