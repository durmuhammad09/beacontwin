"""
The provider-agnostic LLM interface.

An LLMProvider turns one chat request (system prompt, conversation, optional
tools) into a call to one LLM API and its answer into an LLMResponse. It
never touches the database and never sees a company id: ai/analyst.py
decides what is sent and runs the tools itself.

Conversation turns (provider neutral):
    {"role": "user", "content": str}
    {"role": "assistant", "content": str, "tool_calls": [ToolCall, ...]}
    {"role": "tool", "results": [ToolResult, ...]}
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Iterator, List, Optional, Tuple, Union


class LLMError(Exception):
    """
    The provider could not give a usable answer. `reason` is a short fixed
    code for logs and metrics (never provider text, which can echo the
    prompt): timeout, connection, rate_limited, http_<status>, malformed,
    too_large, unsupported.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict  # JSON schema of the arguments (type: object)


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    name: str
    content: str
    is_error: bool = False


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    stop_reason: Optional[str] = None


# stream() yields ("delta", str) for text as it arrives, then exactly one
# ("done", LLMResponse) with the complete answer and its tool calls.
StreamEvent = Tuple[str, Union[str, LLMResponse]]


class LLMProvider(ABC):
    name: str = ""
    supports_tools: bool = True

    def __init__(self, model: str, timeout_seconds: int, max_retries: int):
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries

    @abstractmethod
    def complete(self, system: str, messages: list, tools: Optional[List[ToolSpec]], max_tokens: int) -> LLMResponse:
        """One request; the whole answer at once."""

    @abstractmethod
    def stream(self, system: str, messages: list, tools: Optional[List[ToolSpec]], max_tokens: int) -> Iterator[StreamEvent]:
        """One request, streamed (see StreamEvent)."""


# ============================================================
# HELPERS SHARED BY THE ADAPTERS
# ============================================================

MAX_TOOL_CALLS_PER_STEP = 6
MAX_TEXT_CHARS = 20000


def checked_text(value) -> str:
    if value is None:
        return ""

    if not isinstance(value, str):
        raise LLMError("malformed")

    return value[:MAX_TEXT_CHARS]


def checked_tool_call(call_id, name, arguments) -> ToolCall:
    """Shape checks only; ai/tools.py validates the arguments themselves."""

    if not isinstance(name, str) or not name or len(name) > 64:
        raise LLMError("malformed")

    if not isinstance(arguments, dict):
        raise LLMError("malformed")

    return ToolCall(id=str(call_id or name)[:100], name=name, arguments=arguments)


def int_or_zero(value) -> int:
    return value if isinstance(value, int) and value >= 0 else 0
