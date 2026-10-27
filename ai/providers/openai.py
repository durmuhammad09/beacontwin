"""
OpenAI Chat Completions over HTTPS, without the SDK.

POST https://api.openai.com/v1/chat/completions with a Bearer key. Tools are
`function` tools; streaming is server-sent events ending with [DONE], with
token usage in the last chunk (stream_options.include_usage).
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


API_URL = "https://api.openai.com/v1/chat/completions"


def _arguments(raw) -> dict:
    if isinstance(raw, dict):
        return raw

    if not isinstance(raw, str):
        raise LLMError("malformed")

    try:
        return json.loads(raw) if raw.strip() else {}
    except ValueError:
        raise LLMError("malformed") from None


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self, api_key: str, model: str, timeout_seconds: int, max_retries: int):
        super().__init__(model, timeout_seconds, max_retries)
        self._api_key = api_key

    def __repr__(self) -> str:  # never show the key
        return f"OpenAIProvider(model={self.model!r})"

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    @staticmethod
    def _messages(system: str, messages: list) -> list:
        converted = [{"role": "system", "content": system}]

        for turn in messages:
            if turn["role"] == "user":
                converted.append({"role": "user", "content": turn["content"]})
            elif turn["role"] == "assistant":
                message = {"role": "assistant", "content": turn.get("content") or None}

                if turn.get("tool_calls"):
                    message["tool_calls"] = [
                        {"id": c.id, "type": "function",
                         "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
                        for c in turn["tool_calls"]
                    ]

                converted.append(message)
            elif turn["role"] == "tool":
                converted += [
                    {"role": "tool", "tool_call_id": r.call_id, "content": r.content} for r in turn["results"]
                ]

                if turn.get("note"):
                    converted.append({"role": "user", "content": turn["note"]})

        return converted

    def _payload(self, system, messages, tools: Optional[List[ToolSpec]], max_tokens: int, stream: bool) -> dict:
        payload = {
            "model": self.model,
            "messages": self._messages(system, messages),
            "max_completion_tokens": max_tokens,
        }

        if tools:
            payload["tools"] = [
                {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
                for t in tools
            ]

        if stream:
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}

        return payload

    def _options(self, stream: bool) -> dict:
        return {"timeout_seconds": self.timeout_seconds, "max_retries": self.max_retries, "stream": stream}

    def complete(self, system, messages, tools, max_tokens) -> LLMResponse:
        body = http.post_json(
            self.name, API_URL, self._headers(), self._payload(system, messages, tools, max_tokens, False),
            **self._options(False),
        )
        return parse_completion(body)

    def stream(self, system, messages, tools, max_tokens) -> Iterator[StreamEvent]:
        response = http.send(
            self.name, API_URL, self._headers(), self._payload(system, messages, tools, max_tokens, True),
            **self._options(True),
        )
        result = LLMResponse()
        calls = {}  # index -> {"id", "name", "arguments"}
        finished = False

        for _, data in http.iter_sse(response):
            if data.strip() == "[DONE]":
                finished = True
                break

            item = http.json_object(data)

            if item.get("error"):
                raise LLMError("stream_error")

            usage = item.get("usage") or {}

            if usage:
                result.input_tokens = int_or_zero(usage.get("prompt_tokens"))
                result.output_tokens = int_or_zero(usage.get("completion_tokens"))

            for choice in item.get("choices") or []:
                if not isinstance(choice, dict):
                    raise LLMError("malformed")

                delta = choice.get("delta") or {}
                text = checked_text(delta.get("content"))

                if text:
                    result.text += text
                    yield "delta", text

                for call in delta.get("tool_calls") or []:
                    slot = calls.setdefault(call.get("index", 0), {"id": None, "name": "", "arguments": ""})
                    slot["id"] = call.get("id") or slot["id"]
                    function = call.get("function") or {}
                    slot["name"] += checked_text(function.get("name"))
                    slot["arguments"] += checked_text(function.get("arguments"))

                if choice.get("finish_reason"):
                    result.stop_reason = choice["finish_reason"]

        if not finished:
            raise LLMError("malformed")  # the stream ended early

        result.tool_calls = [
            checked_tool_call(slot["id"], slot["name"], _arguments(slot["arguments"]))
            for _, slot in sorted(calls.items(), key=lambda kv: kv[0] if isinstance(kv[0], int) else 0)
        ][:MAX_TOOL_CALLS_PER_STEP]
        yield "done", result


def parse_completion(body: dict) -> LLMResponse:
    choices = body.get("choices")

    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise LLMError("malformed")

    message = choices[0].get("message")

    if not isinstance(message, dict):
        raise LLMError("malformed")

    result = LLMResponse(text=checked_text(message.get("content")), stop_reason=choices[0].get("finish_reason"))

    for call in message.get("tool_calls") or []:
        if not isinstance(call, dict):
            raise LLMError("malformed")

        function = call.get("function") or {}
        result.tool_calls.append(checked_tool_call(call.get("id"), function.get("name"), _arguments(function.get("arguments"))))

    usage = body.get("usage") or {}
    result.input_tokens = int_or_zero(usage.get("prompt_tokens"))
    result.output_tokens = int_or_zero(usage.get("completion_tokens"))
    result.tool_calls = result.tool_calls[:MAX_TOOL_CALLS_PER_STEP]
    return result
