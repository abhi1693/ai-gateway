from dataclasses import replace

from .capabilities import Capabilities
from .gpt import GPT


class SearchGPT(GPT):
    @classmethod
    def matches(cls, name: str) -> bool:
        return name.startswith(
            ("gpt-5-search-api", "gpt-4o-search-preview", "gpt-4o-mini-search-preview")
        )

    def request_capabilities(self, caps: Capabilities) -> Capabilities:
        if caps.video_only or caps.image_only:
            return caps
        return replace(caps, web_search=caps.web_search is not False, search_only=True)
