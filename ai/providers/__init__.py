"""
LLM provider adapters: anthropic (Claude API), openai, ollama (local).
"none" has no adapter: the deterministic answer is the answer.
"""

from typing import Optional

from ai.config import AIConfig
from ai.providers.base import LLMError, LLMProvider


def get_provider(name: str, config: AIConfig) -> Optional[LLMProvider]:
    """The adapter for a provider configured on this server, or None."""

    if name not in config.configured or name == "none":
        return None

    options = {"timeout_seconds": config.timeout_seconds, "max_retries": config.max_retries}

    if name == "anthropic":
        from ai.providers.anthropic import AnthropicProvider

        return AnthropicProvider(config.anthropic_api_key, config.anthropic_model, **options)

    if name == "openai":
        from ai.providers.openai import OpenAIProvider

        return OpenAIProvider(config.openai_api_key, config.openai_model, **options)

    if name == "ollama":
        from ai.providers.ollama import OllamaProvider

        return OllamaProvider(config.ollama_host, config.ollama_model, **options)

    return None


__all__ = ["LLMError", "LLMProvider", "get_provider"]
