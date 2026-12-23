"""Normalize Responses input for gateway policy and provider adapters."""

from .base import COMMON, RequestAdapter, nested_option, text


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

    @staticmethod
    def apply_options(body, data):
        """Overlay policy-selected chat controls without losing native options."""
        if effort := data.get("reasoning_effort"):
            body["reasoning"] = {**body.get("reasoning", {}), "effort": effort}
        if "response_format" in data and "format" not in body.get("text", {}):
            fmt = data["response_format"]
            if fmt["type"] == "json_schema":
                fmt = {**fmt["json_schema"], "type": "json_schema"}
            body["text"] = {**body.get("text", {}), "format": fmt}

    @staticmethod
    def translation_error(body, protocol, data):
        """Reject semantics the destination adapter would otherwise drop."""
        if protocol not in ("chat", "messages", "responses", "codex"):
            return "unsupported_responses_model"
        if (body.get("reasoning") or {}).keys() - {"effort"} or (
            body.get("text") or {}
        ).keys() - {"format"}:
            return "unsupported_responses_options"
        if protocol in ("codex", "responses") and (
            "tools" in data
            or any(m["role"] == "tool" or "tool_calls" in m for m in data["messages"])
        ):
            return "unsupported_tools"
        if any(
            tool.keys() - {"name", "type", "parameters", "description", "strict"}
            for tool in body.get("tools", ())
        ):
            return "unsupported_responses_options"
        choice = body.get("tool_choice", "auto")
        if isinstance(choice, dict):
            if choice.get("type") != "function" or choice.keys() - {"type", "name"}:
                return "unsupported_responses_options"
        elif choice not in ("auto", "none", "required"):
            return "unsupported_responses_options"
        return None

    def generation(self, limit):
        return {"max_output_tokens": limit, "store": False}

    def tool(self, tool):
        if (
            tool.get("type") != "function"
            or not isinstance(tool.get("name"), str)
            or not tool["name"]
        ):
            raise ValueError
        return nested_option(tool)

    def options(self, body, view, version, count_only):
        choice = body.get("tool_choice")
        if isinstance(choice, dict) and choice.get("type") == "function":
            view["tool_choice"] = self.tool(choice)
        if "parallel_tool_calls" in body:
            if type(body["parallel_tool_calls"]) is not bool:
                raise TypeError
            if "tools" in view:
                view["parallel_tool_calls"] = body["parallel_tool_calls"]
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

    def messages(self, source):
        """Consecutive calls belong to one assistant turn, even with reversed results."""
        calls = []
        for item in source:
            kind = item.get("type", "message")
            if kind == "function_call":
                calls.append(_call(item))
                continue
            if calls:
                yield {"role": "assistant", "content": "", "tool_calls": calls}
                calls = []
            if kind == "function_call_output":
                if not isinstance(item["output"], str):
                    raise ValueError
                yield {
                    "role": "tool",
                    "tool_call_id": _call_id(item),
                    "content": item["output"],
                }
            else:
                yield self.message(item)
        if calls:
            yield {"role": "assistant", "content": "", "tool_calls": calls}


def _call_id(item):
    value = item["call_id"]
    if not isinstance(value, str) or not value:
        raise ValueError
    return value


def _call(item):
    name = item["name"]
    arguments = item["arguments"]
    if not isinstance(name, str) or not name or not isinstance(arguments, str):
        raise ValueError
    return {
        "id": _call_id(item),
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }
