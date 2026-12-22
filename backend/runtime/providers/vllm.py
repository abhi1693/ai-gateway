from dataclasses import dataclass

from .embedding import metadata
from .local_embeddings import LocalDefinition


@dataclass(frozen=True)
class VLLM(LocalDefinition):
    id: str = "vllm"
    name: str = "vLLM"
    url: str = "http://vllm:8000/v1"
    local: bool = True

    async def vector_names(self, client, base, models):
        # An embedding-only server can expose several names for its served model.
        schema = await metadata(client, "GET", base + "/openapi.json")
        paths = schema["paths"]
        if (
            "post" in paths.get("/v1/embeddings", {})
            and "/v1/chat/completions" not in paths
        ):
            return set(models)
        return set()
