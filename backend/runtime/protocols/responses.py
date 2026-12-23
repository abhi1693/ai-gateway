import json

from .base import COMMON, RequestAdapter, text


class Responses(RequestAdapter):
    name = "responses"
    fields = COMMON | {
        "input",
        "instructions",
        "max_output_tokens",
        "reasoning",
        "text",
        "temperature",
        "top_p",
        "store",
        "parallel_tool_calls",
    }
    count_path = "responses/input_tokens"
    count_fields = (
        fields
        - {"max_output_tokens", "temperature", "top_p", "store", "metadata", "stream"}
    ) | {"truncation", "personality"}
    input_key = "input"
    accepts_string = True
    instruction_key = "instructions"

    def generation(self, limit):
        return {"max_output_tokens": limit, "store": False}

    def valid_tool(self, tool):
        return tool.get("type") == "function"

    def options(self, body, view, version, count_only):
        if "max_output_tokens" in body:
            view["max_tokens"] = body["max_output_tokens"]
        if not isinstance(body.get("store", False), bool):
            raise TypeError
        options = body.get("text", {})
        for name in ("temperature", "top_p"):
            if name in body:
                view[name] = body[name]
        return options, body.get("reasoning", {}).get("effort")

    def part(self, block):
        if block["type"] == "input_image":
            if block.keys() - {"type", "image_url", "detail"}:
                raise ValueError
            return {
                "type": "image_url",
                "image_url": {
                    "url": block["image_url"],
                    "detail": block.get("detail", "auto"),
                },
            }
        return {"type": "text", "text": text([block], ("input_text", "output_text"))}

    def message(self, msg):
        kind = msg.get("type", "message")
        if kind in ("function_call", "function_call_output"):
            if not isinstance(
                msg.get("arguments" if kind == "function_call" else "output"), str
            ):
                raise ValueError
            return {
                "role": "assistant" if kind == "function_call" else "user",
                "content": json.dumps(msg),
            }
        return super().message(msg)
