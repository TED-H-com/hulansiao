"""OpenRouter adapter: the OpenAI-compatible chat endpoint at {base}/v1/chat/completions.

Differences from OpenAI, per the OpenRouter API reference:

* The system prompt is a ``system`` message and the output cap is ``max_tokens``.
* ``temperature`` is sent on free-text requests (unsupported parameters are dropped by the
  router). Structured requests send ``provider.require_parameters: true`` so they are routed
  only to endpoints that support ``response_format`` json_schema; they omit ``temperature`` so
  that requirement does not exclude reasoning models that ignore it.
* The optional attribution header ``X-OpenRouter-Title`` names the project and nothing else;
  no ``HTTP-Referer`` is sent.
* Errors are ``{"error": {"code", "message", "metadata"}}`` with the HTTP status equal to the
  code; 402 means no credits and 403 is a moderation block (raised as LLMRefusalError). Errors
  after streaming started arrive as an SSE chunk with a top-level ``error``. SSE comment lines
  (``: OPENROUTER PROCESSING``) are keep-alives and are skipped.
"""

from __future__ import annotations

from typing import Final

from hulansiao.llm.base import HttpOptions, ProviderInfo
from hulansiao.llm.openai import ChatDialect, OpenAIClient

OPENROUTER: Final = ChatDialect(
    info=ProviderInfo("openrouter", "OpenRouter", "OPENROUTER_API_KEY"),
    system_role="system",
    max_tokens_field="max_tokens",
    temperature=True,
    require_parameters=True,
    moderation_403=True,
    headers={"X-OpenRouter-Title": "hulansiao"},
)


class OpenRouterClient(OpenAIClient):
    """LLMClient for OpenRouter (any routed model, e.g. ``openai/gpt-6-luna``)."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None,
        base_url: str = "https://openrouter.ai/api",
        options: HttpOptions | None = None,
    ) -> None:
        super().__init__(
            model=model, api_key=api_key, base_url=base_url, options=options, dialect=OPENROUTER
        )
