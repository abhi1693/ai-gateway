"""Map OpenAI Responses search events to gateway evidence and chat citations."""

from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from token_policy import Meter


def annotate(
    response: dict[str, Any], result: dict[str, Any], meter: "Meter|None"
) -> None:
    calls = {}
    queries: list[str] = []
    sources = {}
    annotations = []
    offset = 0
    for item in response["output"]:
        if item["type"] == "web_search_call" and item.get("status") == "completed":
            action = item.get("action") or {}
            kind = action.get("type", "search")
            if kind not in ("search", "open_page", "find_in_page"):
                continue
            identifier = item.get("id")
            if not isinstance(identifier, str) or identifier in calls:
                continue
            calls[identifier] = kind
            if kind == "search":
                values = action.get("queries") or [action.get("query")]
                if isinstance(values, list):
                    for q in values:
                        if isinstance(q, str) and q and len(queries) < 10:
                            queries.append(q[:512])
        if item["type"] != "message":
            continue
        for part in item["content"]:
            if part["type"] != "output_text":
                continue
            for note in part.get("annotations") or ():
                if note.get("type") != "url_citation":
                    continue
                url = note.get("url")
                start, end = note.get("start_index"), note.get("end_index")
                if (
                    not isinstance(url, str)
                    or len(url) > 4096
                    or type(start) != int
                    or type(end) != int
                    or not 0 <= start < end <= len(part["text"])
                ):
                    continue
                try:
                    parsed = urlsplit(url)
                    if (
                        parsed.scheme not in ("http", "https")
                        or not parsed.hostname
                        or parsed.username
                        or parsed.password
                    ):
                        continue
                except ValueError:
                    continue
                title = note.get("title")
                source = {
                    "title": title[:256] if isinstance(title, str) else parsed.hostname,
                    "url": url,
                }
                sources[url] = source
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
            offset += len(part["text"])
    searches = {key for key, value in calls.items() if value == "search"}
    if meter:
        if searches and meter.run:
            meter.call["search_provider"] = "openai"
        meter.operations.update(calls)
        meter.searches.update(searches)
        if meter.run:
            meter.run.operations += len(calls)
            meter.run.search_attempts += len(searches)
        if meter.pricing:
            meter.pricing.count("searches", len(searches))
    result["web_search_calls"] = len(searches)
    if searches:
        result["web_search_provider"] = "openai"
        result["web_search_details"] = {"sources": list(sources.values())}
        if queries and (not meter or meter.include_search_query):
            result["web_search_details"]["query"] = " · ".join(queries)
    if annotations:
        result["choices"][0]["message"]["annotations"] = annotations
