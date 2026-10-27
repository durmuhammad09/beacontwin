"""
A local Ollama server (POST {OLLAMA_HOST}/api/chat).

Plain http is allowed here only, because Ollama normally runs on the same
machine or private network. Streaming is one JSON object per line.
"""

import re
from typing import Iterator

from ai.providers import http
from ai.providers.base import (
    MAX_TOOL_CALLS_PER_STEP,
    LLMError,
    LLMProvider,
    LLMResponse,
    StreamEvent,
    checked_text,
    checked_tool_call,
    int_or_zero,
)


THINK = re.compile(r"<think>.*?</think>", flags=re.DOTALL)


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(self, host: str, model: str, timeout_seconds: int, max_retries: int):
        super().__init__(model, timeout_seconds, max_retries)
        self.url = f"{host.rstrip('/')}/api/chat"

    @staticmethod
    def _messages(system: str, messages: list) -> list:
        converted = [{"role": "system", "content": system}]

        for turn in messages:
            if turn["role"] == "user":
                converted.append({"role": "user", "content": turn["content"]})
            elif turn["role"] == "assistant":
                message = {"role": "assistant", "content": turn.get("content") or ""}

                if turn.get("tool_calls"):
                    message["tool_calls"] = [
                        {"function": {"name": c.name, "arguments": c.arguments}} for c in turn["tool_calls"]
                    ]

                converted.append(message)
            elif turn["role"] == "tool":
                converted += [{"role": "tool", "content": r.content, "tool_name": r.name} for r in turn["results"]]

                if turn.get("note"):
                    converted.append({"role": "user", "content": turn["note"]})

        return converted

    def _payload(self, system, messages, tools, max_tokens, stream: bool) -> dict:
        payload = {
            "model": self.model,
            "messages": self._messages(system, messages),
            "stream": stream,
            "think": False,
            "options": {"temperature": 0.2, "num_predict": max_tokens},
        }

        if tools:
            payload["tools"] = [
                {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
                for t in tools
            ]

        return payload

    def _options(self, stream: bool) -> dict:
        return {
            "timeout_seconds": self.timeout_seconds, "max_retries": self.max_retries,
            "stream": stream, "allow_http": True,
        }

    def complete(self, system, messages, tools, max_tokens) -> LLMResponse:
        body = http.post_json(
            self.name, self.url, {"Content-Type": "application/json"},
            self._payload(system, messages, tools, max_tokens, False), **self._options(False),
        )
        result = LLMResponse()
        _add_chunk(result, body)
        result.text = THINK.sub("", result.text).strip()
        return result

    def stream(self, system, messages, tools, max_tokens) -> Iterator[StreamEvent]:
        response = http.send(
            self.name, self.url, {"Content-Type": "application/json"},
            self._payload(system, messages, tools, max_tokens, True), **self._options(True),
        )
        result = LLMResponse()
        finished = False

        for item in http.iter_ndjson(response):
            text = _add_chunk(result, item)

            if text:
                yield "delta", text

            if item.get("done"):
                finished = True
                break

        if not finished:
            raise LLMError("malformed")

        result.text = THINK.sub("", result.text).strip()
        yield "done", result


def _add_chunk(result: LLMResponse, item: dict) -> str:
    """Merge one response object (or stream line) into result; returns its new text."""

    if item.get("error"):
        raise LLMError("stream_error")

    message = item.get("message")

    if not isinstance(message, dict):
        raise LLMError("malformed")

    text = checked_text(message.get("content"))
    result.text += text

    for call in message.get("tool_calls") or []:
        function = (call or {}).get("function") or {}
        index = len(result.tool_calls)
        result.tool_calls.append(checked_tool_call(f"call_{index}", function.get("name"), function.get("arguments")))

    result.tool_calls = result.tool_calls[:MAX_TOOL_CALLS_PER_STEP]

    if item.get("done"):
        result.input_tokens = int_or_zero(item.get("prompt_eval_count"))
        result.output_tokens = int_or_zero(item.get("eval_count"))
        result.stop_reason = item.get("done_reason") or "stop"

    return text
