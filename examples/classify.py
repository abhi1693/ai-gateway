"""Classify through a gateway alias. Reuse the same job ID across retries."""

import os

import httpx
from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    label: str


async def classify(job_id, text, accept):
    base = os.environ["AI_BASE_URL"].rstrip("/")  # Include /v1
    token = os.environ["API_TOKEN"]
    model = os.environ["AI_ALIAS"]  # e.g. classify
    headers = {"Authorization": f"Bearer {token}"}
    schema = Answer.model_json_schema()
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": text}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "answer", "strict": True, "schema": schema},
        },
    }
    async with httpx.AsyncClient(base_url=base, headers=headers, timeout=30) as api:
        options = await api.options("chat/completions", params={"model": model})
        options.raise_for_status()
        preview = await api.post(
            "chat/completions/validate", json={**payload, "validation_schema": schema}
        )
        preview.raise_for_status()
        if not preview.json()["valid"]:
            raise ValueError(preview.json()["error"])
        async with AsyncOpenAI(
            api_key=token, base_url=base, max_retries=0, timeout=120
        ) as client:
            reply = await client.chat.completions.create(
                **payload,
                extra_body={"validation_schema": schema},
                extra_headers={"Idempotency-Key": job_id, "X-AI-Trace": "true"},
            )
        trace = reply.routing
        if trace["requested"] != model or trace["outcome"] != "completed":
            raise RuntimeError("Unexpected alias or outcome")
        (choice,) = reply.choices
        if choice.finish_reason != "stop" or choice.message.refusal:
            raise RuntimeError("Incomplete response")
        result = Answer.model_validate_json(choice.message.content)
        return trace["trace_id"], reply.model, result, accept(text, result)
