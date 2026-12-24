from dataclasses import dataclass
from typing import ClassVar

import httpx
from config.settings import Provider

from .embedding import metadata
from .local_embeddings import LocalDefinition
from .transport import Payload


@dataclass(frozen=True)
class LMStudio(LocalDefinition):
    responses_api: ClassVar[bool] = True
    id: str = "lmstudio"
    name: str = "LM Studio"
    url: str = "http://host.docker.internal:1234/v1"
    local: bool = True

    text_inputs_only: ClassVar[bool] = True

    async def vector_names(
        self, client: httpx.AsyncClient, base: str, models: dict[str, str]
    ) -> set[str]:
        rows = await metadata(client, "GET", base + "/api/v1/models")
        found: set[str] = set()
        for row in rows["models"]:
            if self.is_embedding(row):
                found.add(row.get("key"))
                found.update(item.get("id") for item in row.get("loaded_instances", []))
        return found.intersection(models)

    def embedding_request(
        self, provider: Provider, data: Payload
    ) -> tuple[str, Payload]:
        body = dict(data)
        body.pop("encoding_format", None)
        return super().embedding_request(provider, body)
