"""
Anthropic Claude (Messages API) over HTTPS, without the SDK.

POST https://api.anthropic.com/v1/messages with x-api-key and
anthropic-version. Tools use `tools` + tool_use / tool_result content
blocks; streaming is server-sent events (`stream: true`).
"""

import json
from typing import Iterator, List, Optional

from ai.providers import http
from ai.providers.base import (
    MAX_TOOL_CALLS_PER_STEP,
    LLMError,
    LLMProvider,
    LLMResponse,
    StreamEvent,
    ToolSpec,
    checked_text,
    checked_tool_call,
    int_or_zero,
)


API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, api_key: str, model: str, timeout_seconds: int, max_retries: int):
        super().__init__(model, timeout_seconds, max_retries)
        self._api_key = api_key

    def __repr__(self) -> str:  # never show the key
        return f"AnthropicProvider(model={self.model!r})"

    # ------------------------------------------------------------
    # request
    # ------------------------------------------------------------

    def _headers(self) -> dict:
        return {
            "x-api-key": self._api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
            "accept": "application/json",
        }

    @staticmethod
    def _messages(messages: list) -> list:
        converted = []

        for turn in messages:
            if turn["role"] == "user":
                converted.append({"role": "user", "content": turn["content"]})
            elif turn["role"] == "assistant":
                blocks = [{"type": "text", "text": turn["content"]}] if turn.get("content") else []
                blocks += [
                    {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
                    for call in turn.get("tool_calls", [])
                ]
                converted.append({"role": "assistant", "content": blocks})
            elif turn["role"] == "tool":
                blocks = [
                    {"type": "tool_result", "tool_use_id": r.call_id, "content": r.content, "is_error": r.is_error}
                    for r in turn["results"]
                ]

                if turn.get("note"):
                    blocks.append({"type": "text", "text": turn["note"]})

                converted.append({"role": "user", "content": blocks})

        return converted

    def _payload(self, system: str, messages: list, tools: Optional[List[ToolSpec]], max_tokens: int, stream: bool) -> dict:
        payload = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": self._messages(messages),
        }

        if tools:
            payload["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools
            ]

        if stream:
            payload["stream"] = True

        return payload

    def _send_options(self, stream: bool) -> dict:
        return {"timeout_seconds": self.timeout_seconds, "max_retries": self.max_retries, "stream": stream}

    # ------------------------------------------------------------
    # whole answer
    # ------------------------------------------------------------

    def complete(self, system, messages, tools, max_tokens) -> LLMResponse:
        body = http.post_json(
            self.name, API_URL, self._headers(), self._payload(system, messages, tools, max_tokens, False),
            **self._send_options(False),
        )
        return parse_message(body)

    # ------------------------------------------------------------
    # streamed
    # ------------------------------------------------------------

    def stream(self, system, messages, tools, max_tokens) -> Iterator[StreamEvent]:
        response = http.send(
            self.name, API_URL, self._headers(), self._payload(system, messages, tools, max_tokens, True),
            **self._send_options(True),
        )
        result = LLMResponse()
        blocks = {}  # index -> {"type", "id", "name", "text" | "json"}
        finished = False

        for event, data in http.iter_sse(response):
            item = http.json_object(data)
            kind = item.get("type") or event

            if kind == "error":
                raise LLMError("stream_error")

            if kind == "message_start":
                usage = (item.get("message") or {}).get("usage") or {}
                result.input_tokens = int_or_zero(usage.get("input_tokens"))
            elif kind == "content_block_start":
                block = item.get("content_block") or {}
                blocks[item.get("index")] = {
                    "type": block.get("type"), "id": block.get("id"), "name": block.get("name"), "text": "", "json": "",
                }
            elif kind == "content_block_delta":
                delta = item.get("delta") or {}
                block = blocks.setdefault(item.get("index"), {"type": "text", "text": "", "json": ""})

                if delta.get("type") == "text_delta":
                    text = checked_text(delta.get("text"))
                    block["text"] += text
                    result.text += text

                    if text:
                        yield "delta", text
                elif delta.get("type") == "input_json_delta":
                    block["json"] += checked_text(delta.get("partial_json"))
            elif kind == "message_delta":
                result.stop_reason = (item.get("delta") or {}).get("stop_reason") or result.stop_reason
                result.output_tokens = int_or_zero((item.get("usage") or {}).get("output_tokens"))
            elif kind == "message_stop":
                finished = True

        if not finished:
            raise LLMError("malformed")  # the stream ended early

        for index in sorted(k for k in blocks if isinstance(k, int)):
            block = blocks[index]

            if block["type"] != "tool_use":
                continue

            try:
                arguments = json.loads(block["json"]) if block["json"].strip() else {}
            except ValueError:
                raise LLMError("malformed") from None

            result.tool_calls.append(checked_tool_call(block["id"], block["name"], arguments))

        result.tool_calls = result.tool_calls[:MAX_TOOL_CALLS_PER_STEP]
        yield "done", result


def parse_message(body: dict) -> LLMResponse:
    content = body.get("content")

    if body.get("type") == "error" or not isinstance(content, list):
        raise LLMError("malformed")

    result = LLMResponse(stop_reason=body.get("stop_reason"))

    for block in content:
        if not isinstance(block, dict):
            raise LLMError("malformed")

        if block.get("type") == "text":
            result.text += checked_text(block.get("text"))
        elif block.get("type") == "tool_use":
            result.tool_calls.append(checked_tool_call(block.get("id"), block.get("name"), block.get("input")))

    usage = body.get("usage") or {}
    result.input_tokens = int_or_zero(usage.get("input_tokens"))
    result.output_tokens = int_or_zero(usage.get("output_tokens"))
    result.tool_calls = result.tool_calls[:MAX_TOOL_CALLS_PER_STEP]
    return result
