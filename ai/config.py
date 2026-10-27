"""
AI analyst configuration from the environment.

Read on every call (cheap), so tests can switch providers with
monkeypatch.setenv. main.py validates it once at startup: an unusable
configuration (unknown provider, the selected hosted provider without an
API key, numbers out of range) stops the API instead of failing later.

    AI_PROVIDER          none (default: deterministic answers only) | ollama | anthropic | openai
    ANTHROPIC_API_KEY    required for anthropic (server-side only, never logged)
    ANTHROPIC_MODEL      default claude-sonnet-5-5
    OPENAI_API_KEY       required for openai
    OPENAI_MODEL         required for openai (no default: model ids change often)
    AI_MODEL             the Ollama model (default qwen3.5:4b)
    OLLAMA_HOST          default http://127.0.0.1:11434
    AI_TIMEOUT_SECONDS   read timeout of one LLM request (default 30, 1-300)
    AI_MAX_RETRIES       retries on 429 / 5xx / timeouts (default 2, 0-5)
    AI_MAX_TOOL_STEPS    LLM calls in one tool-calling answer (default 4, 1-8)
    AI_MAX_OUTPUT_TOKENS output tokens per LLM call (default 600, 50-4000)
    AI_MAX_TOTAL_TOKENS  input + output tokens of one question, all steps (default 30000)
    LOG_AI_PROMPTS       true: also log the (PII-redacted) prompts; default false

A hosted provider whose key is set is "configured" even when it is not
AI_PROVIDER, so a company can choose it in its settings. Ollama is only
configured when AI_PROVIDER=ollama (there is no key to tell us a local
server exists).
"""

import os
from dataclasses import dataclass, field
from typing import Tuple
from urllib.parse import urlparse


PROVIDERS = ("none", "ollama", "anthropic", "openai")

PLACEHOLDERS = {"", "change_me", "changeme", "replace_me", "your_key_here"}

DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5-5"
DEFAULT_OLLAMA_MODEL = "qwen3.5:4b"
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _int(name: str, default: int, low: int, high: int) -> int:
    raw = _env(name, str(default))

    try:
        value = int(float(raw))
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number.") from None

    if not low <= value <= high:
        raise RuntimeError(f"{name} must be between {low} and {high}.")

    return value


def _key(name: str) -> str:
    value = _env(name)
    return "" if value.lower() in PLACEHOLDERS else value


@dataclass(frozen=True)
class AIConfig:
    provider: str = "none"
    timeout_seconds: int = 30
    max_retries: int = 2
    max_tool_steps: int = 4
    max_output_tokens: int = 600
    max_total_tokens: int = 30000
    log_prompts: bool = False
    anthropic_api_key: str = field(default="", repr=False)
    anthropic_model: str = DEFAULT_ANTHROPIC_MODEL
    openai_api_key: str = field(default="", repr=False)
    openai_model: str = ""
    ollama_host: str = DEFAULT_OLLAMA_HOST
    ollama_model: str = DEFAULT_OLLAMA_MODEL

    @property
    def configured(self) -> Tuple[str, ...]:
        """Providers a company may choose: none, plus every provider usable on this server."""

        names = ["none"]

        if self.provider == "ollama":
            names.append("ollama")

        if self.anthropic_api_key:
            names.append("anthropic")

        if self.openai_api_key and self.openai_model:
            names.append("openai")

        return tuple(names)

    def model_for(self, provider: str) -> str:
        return {
            "anthropic": self.anthropic_model,
            "openai": self.openai_model,
            "ollama": self.ollama_model,
        }.get(provider, "")


def load() -> AIConfig:
    """The current configuration. Raises RuntimeError when it is unusable."""

    provider = _env("AI_PROVIDER", "none").lower() or "none"

    if provider not in PROVIDERS:
        raise RuntimeError(f"AI_PROVIDER must be one of: {', '.join(PROVIDERS)}.")

    config = AIConfig(
        provider=provider,
        timeout_seconds=_int("AI_TIMEOUT_SECONDS", 30, 1, 300),
        max_retries=_int("AI_MAX_RETRIES", 2, 0, 5),
        max_tool_steps=_int("AI_MAX_TOOL_STEPS", 4, 1, 8),
        max_output_tokens=_int("AI_MAX_OUTPUT_TOKENS", 600, 50, 4000),
        max_total_tokens=_int("AI_MAX_TOTAL_TOKENS", 30000, 1000, 500000),
        log_prompts=_env("LOG_AI_PROMPTS", "false").lower() == "true",
        anthropic_api_key=_key("ANTHROPIC_API_KEY"),
        anthropic_model=_env("ANTHROPIC_MODEL") or DEFAULT_ANTHROPIC_MODEL,
        openai_api_key=_key("OPENAI_API_KEY"),
        openai_model=_env("OPENAI_MODEL"),
        ollama_host=(_env("OLLAMA_HOST") or DEFAULT_OLLAMA_HOST).rstrip("/"),
        ollama_model=_env("AI_MODEL") or DEFAULT_OLLAMA_MODEL,
    )

    # The selected provider must be usable: refuse to start rather than
    # silently answering without the LLM the operator asked for.
    if provider == "anthropic" and not config.anthropic_api_key:
        raise RuntimeError("ANTHROPIC_API_KEY must be set when AI_PROVIDER=anthropic.")

    if provider == "openai" and not config.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY must be set when AI_PROVIDER=openai.")

    if provider == "openai" and not config.openai_model:
        raise RuntimeError("OPENAI_MODEL must be set when AI_PROVIDER=openai (a current model id).")

    parsed = urlparse(config.ollama_host)

    if provider == "ollama" and (parsed.scheme not in ("http", "https") or not parsed.netloc):
        raise RuntimeError("OLLAMA_HOST must be an http(s) URL such as http://127.0.0.1:11434.")

    return config
